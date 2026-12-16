"""
jitjat-core v9.0 — Single-file SQLite WAL hybrid memory engine.

Upgrades in v9.0:
- MemScene Consolidation & Evidence-vs-Belief `Reflect`: consolidates related multi-session
  memories into compact provenance-linked scene/entity summaries while keeping raw evidence
  strictly separate from derived beliefs (superseding/forgetting invalidates derived beliefs
  with 0 ghosts) + 2nd-hop reconstructive recall for counting/multi-session synthesis queries.
- Ratchet Anti-Drift & Skill-V Evidence Gate: bounded active cap on procedural skills and
  evidence-gated versioned skill replacement.
"""
import hashlib
import json
import math
import re
import sqlite3
import time
from pathlib import Path
from typing import Callable

import numpy as np

from .calendar_anchor import anchor_exact_calendar, extract_query_date_window, parse_session_date
from .embedder import LocalEmbedder
from .pldsb_engine import select_budgeted_context

TOKEN_RE = re.compile(r"[a-z0-9_]+")
ENTITY_RE = re.compile(r"\b[A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,})?\b")
FTS_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "by", "can", "could", "did", "do", "does",
    "doing", "for", "from", "had", "has", "have", "having", "he", "her", "here", "hers", "him", "his", "how",
    "i", "if", "in", "into", "is", "it", "its", "just", "me", "my", "no", "not", "of", "on", "or", "our",
    "she", "should", "so", "some", "that", "the", "their", "them", "then", "there", "these", "they", "this",
    "to", "too", "up", "us", "very", "was", "we", "were", "what", "when", "where", "which", "who", "whom",
    "why", "will", "with", "would", "you", "your", "yours", "about", "tell", "many", "much", "any", "get",
    "got", "like", "know", "think", "also", "really", "more", "most", "one", "two",
}
STOP_ENTS = {
    "The", "This", "That", "When", "Where", "What", "Who", "How", "Why", "Did", "Does",
    "Have", "Has", "Was", "Were", "Are", "Yes", "Not", "Date", "Session", "Today", "User", "Assistant",
    "Which", "Would", "Could", "Should", "Speaker", "Anchor",
}


def _extract_entities(text: str) -> list[str]:
    return sorted({m.lower() for m in ENTITY_RE.findall(text) if m not in STOP_ENTS and len(m) >= 3})


def _extract_comparative_subclauses(query: str) -> list[str]:
    """Deterministic zero-LLM sub-clause extraction for two-event / comparative queries."""
    q = query.strip()
    subs: list[str] = []
    # Pattern 1: "... between <A> and <B>?"
    m_bet = re.search(r"\bbetween\s+(.{6,80}?)\s+and\s+(.{6,80}?)(?:\?|$|,|\.)", q, flags=re.IGNORECASE)
    if m_bet:
        subs.extend([m_bet.group(1).strip(), m_bet.group(2).strip()])
    # Pattern 2: "Which ... first/earlier/longer/more ...: <A> or <B>?" or "... <A> or <B>?"
    if not subs:
        m_or = re.search(r"(?:first|earlier|later|before|more|longer|came|happened|did i)[^?]*?[,:]\s*(.{6,80}?)\s+or\s+(.{6,80}?)(?:\?|$)", q, flags=re.IGNORECASE)
        if not m_or:
            m_or = re.search(r"\b(?:did i|was|were)\s+(.{6,70}?)\s+or\s+(.{6,70}?)(?:\s+(?:first|earlier|later|before))?(?:\?|$)", q, flags=re.IGNORECASE)
        if m_or:
            subs.extend([m_or.group(1).strip(), m_or.group(2).strip()])
    # Filter to clauses that carry real content tokens
    clean = []
    for s in subs:
        toks = [t for t in TOKEN_RE.findall(s.lower()) if len(t) >= 2 and t not in FTS_STOPWORDS]
        if len(toks) >= 2:
            clean.append(s)
    return clean[:2]


class JITJATEngine:
    def __init__(
        self,
        db_path: str | Path = ":memory:",
        embed_fn: Callable[[list[str]], np.ndarray | list[list[float]]] | None = None,
        use_local_embedder: bool = True,
        allow_model_download: bool = True,
        decay_half_life_days: float = 0.0,
    ):
        self.db_path = str(db_path)
        self.decay_half_life_days = float(decay_half_life_days)
        self._embed_fn = embed_fn
        self.local_embedder: LocalEmbedder | None = None
        if embed_fn is None and use_local_embedder:
            self.local_embedder = LocalEmbedder(allow_download=allow_model_download)
            self.embedder_backend = self.local_embedder.backend
        elif embed_fn is not None:
            self.embedder_backend = "custom-embed-fn"
        else:
            self.embedder_backend = "disabled"

        self.conn = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA busy_timeout=30000;")
        self.has_sqlite_vec = self._try_load_sqlite_vec()
        self._init_schema()

    def _try_load_sqlite_vec(self) -> bool:
        try:
            import sqlite_vec
            self.conn.enable_load_extension(True)
            sqlite_vec.load(self.conn)
            self.conn.enable_load_extension(False)
            return True
        except Exception:
            try:
                self.conn.enable_load_extension(False)
            except Exception:
                pass
            return False

    def _encode_texts(self, texts: list[str]) -> np.ndarray | None:
        if not texts:
            return None
        if self._embed_fn is not None:
            arr = np.asarray(self._embed_fn(texts), dtype=np.float32)
            norms = np.linalg.norm(arr, axis=1, keepdims=True) + 1e-8
            return arr / norms
        if self.local_embedder is not None:
            return self.local_embedder.encode(texts)
        return None

    def _init_schema(self):
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS jitjat_memories (
                mem_id TEXT PRIMARY KEY,
                scope TEXT NOT NULL DEFAULT 'default',
                text TEXT NOT NULL,
                anchored_text TEXT NOT NULL,
                speaker TEXT NOT NULL DEFAULT '',
                session_id TEXT NOT NULL DEFAULT 'default',
                event_date TEXT NOT NULL DEFAULT '',
                entity_key TEXT NOT NULL DEFAULT '',
                source_id TEXT NOT NULL DEFAULT '',
                depends_on_json TEXT NOT NULL DEFAULT '[]',
                entities_json TEXT NOT NULL DEFAULT '[]',
                tags_json TEXT NOT NULL DEFAULT '[]',
                kind TEXT NOT NULL DEFAULT 'VERBATIM',
                polarity INTEGER NOT NULL DEFAULT 1,
                verification_status TEXT NOT NULL DEFAULT 'VERIFIED',
                modality TEXT NOT NULL DEFAULT 'text',
                media_uri TEXT NOT NULL DEFAULT '',
                evidence_span TEXT NOT NULL DEFAULT '',
                tokens INTEGER NOT NULL DEFAULT 25,
                order_idx INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'ACTIVE',
                superseded_by TEXT NOT NULL DEFAULT '',
                valid_from INTEGER NOT NULL,
                valid_until INTEGER NOT NULL DEFAULT 0,
                access_count INTEGER NOT NULL DEFAULT 0,
                embedding_blob BLOB,
                evidence_count INTEGER NOT NULL DEFAULT 1,
                retention_protected INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS jitjat_raw_sources (
                source_id TEXT PRIMARY KEY,
                scope TEXT NOT NULL DEFAULT 'default',
                raw_text TEXT NOT NULL,
                modality TEXT NOT NULL DEFAULT 'text',
                media_uri TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'ACTIVE',
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS jitjat_source_provenance (
                source_id TEXT NOT NULL,
                mem_id TEXT NOT NULL,
                PRIMARY KEY (source_id, mem_id)
            );
            CREATE TABLE IF NOT EXISTS jitjat_entity_links (
                scope TEXT NOT NULL,
                entity TEXT NOT NULL,
                mem_id TEXT NOT NULL,
                PRIMARY KEY (scope, entity, mem_id)
            );
            CREATE TABLE IF NOT EXISTS jitjat_dependencies (
                scope TEXT NOT NULL,
                parent_entity_key TEXT NOT NULL,
                child_mem_id TEXT NOT NULL,
                PRIMARY KEY (scope, parent_entity_key, child_mem_id)
            );
            CREATE TABLE IF NOT EXISTS jitjat_tx_log (
                tx_id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp_utc INTEGER NOT NULL,
                scope TEXT NOT NULL,
                op TEXT NOT NULL,
                entity_key TEXT NOT NULL,
                target_ids_json TEXT NOT NULL,
                reason TEXT NOT NULL
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS jitjat_fts USING fts5(
                mem_id UNINDEXED,
                scope UNINDEXED,
                anchored_text,
                speaker,
                event_date,
                entity_key,
                tags,
                tokenize='porter unicode61'
            );
            CREATE INDEX IF NOT EXISTS idx_jm_scope_status ON jitjat_memories(scope, status);
            CREATE INDEX IF NOT EXISTS idx_jm_scope_ek ON jitjat_memories(scope, entity_key, status);
            CREATE INDEX IF NOT EXISTS idx_jel_scope_ent ON jitjat_entity_links(scope, entity);
            CREATE INDEX IF NOT EXISTS idx_jsp_src ON jitjat_source_provenance(source_id);
        """)
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(jitjat_memories)").fetchall()}
        if "evidence_count" not in cols:
            self.conn.execute("ALTER TABLE jitjat_memories ADD COLUMN evidence_count INTEGER NOT NULL DEFAULT 1")
        if "retention_protected" not in cols:
            self.conn.execute("ALTER TABLE jitjat_memories ADD COLUMN retention_protected INTEGER NOT NULL DEFAULT 0")
        self.conn.commit()

    def _log_tx(self, scope: str, op: str, entity_key: str, target_ids: list[str], reason: str):
        self.conn.execute(
            "INSERT INTO jitjat_tx_log (timestamp_utc, scope, op, entity_key, target_ids_json, reason) VALUES (?, ?, ?, ?, ?, ?)",
            (int(time.time()), scope, op, entity_key, json.dumps(target_ids), reason[:180]),
        )

    def register_raw_source(self, source_id: str, raw_text: str, *, scope: str = "default", modality: str = "text", media_uri: str = "") -> dict:
        self.conn.execute(
            "INSERT OR REPLACE INTO jitjat_raw_sources (source_id, scope, raw_text, modality, media_uri, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'ACTIVE', ?)",
            (source_id, scope, raw_text, modality, media_uri, int(time.time())),
        )
        self.conn.commit()
        return {"source_id": source_id, "scope": scope, "chars": len(raw_text)}

    @staticmethod
    def _clean_for_embed(text: str, speaker: str = "", event_date: str = "", include_date: bool = False) -> str:
        c = re.sub(r"\[SPEAKER:\s*([^\]]+)\]", r"\1:", text)
        c = re.sub(r"\[(?:DATE ANCHOR|SESSION USER OVERVIEW)[^\]]*\]", "", c).strip()
        if speaker and not c.lower().startswith(speaker.lower()):
            c = f"{speaker}: {c}"
        if include_date and event_date:
            return f"[{event_date}] {c}"
        return c

    @staticmethod
    def _format_context_line(m: dict) -> str:
        body = re.sub(r"^\[SPEAKER:\s*[^\]]+\]\s*", "", str(m["text"])).strip()
        if int(m["polarity"]) < 0:
            return f"[GOVERNING RULE (-1)] {body}"
        spk = str(m.get("speaker") or "").strip()
        edate = str(m.get("event_date") or "").strip()
        kind = str(m.get("kind") or "VERBATIM").strip()
        prefix = f"[{edate}] " if edate else ""
        if kind not in ("VERBATIM", "MEMCELL", "SESSION_OVERVIEW", ""):
            prefix = f"[{kind}] {prefix}"
        if spk and not body.lower().startswith(spk.lower() + ":"):
            return f"{prefix}{spk}: {body}"
        return f"{prefix}{body}"

    def remember(
        self,
        text: str,
        *,
        scope: str = "default",
        session_id: str = "default",
        event_date: str = "",
        speaker: str = "",
        entity_key: str = "",
        source_id: str = "",
        derived_from_sources: list[str] | None = None,
        depends_on: list[str] | None = None,
        tags: list[str] | None = None,
        kind: str = "VERBATIM",
        polarity: int = 1,
        verification_status: str = "VERIFIED",
        modality: str = "text",
        media_uri: str = "",
        evidence_span: str = "",
        cascade_on_update: bool = True,
        evidence_weight: int = 1,
        protect_retention: bool = False,
        force_overwrite: bool = False,
    ) -> dict:
        now = int(time.time())
        sc = scope.strip().lower() or "default"
        ek = entity_key.strip().lower()
        ver = verification_status.strip().upper()
        if ver not in ("VERIFIED", "UNVERIFIED", "REFUTED"):
            raise ValueError(f"Invalid verification_status: {verification_status}")
        ev_w = max(1, int(evidence_weight))
        prot_flag = 1 if (protect_retention or polarity < 0 or (kind.upper() == "PROCEDURAL" and ver == "VERIFIED")) else 0

        anchored = anchor_exact_calendar(text.strip(), event_date) if event_date else text.strip()
        anchored_store = f"[SPEAKER: {speaker}] {anchored}" if (speaker and f"[SPEAKER: {speaker}]" not in anchored) else anchored

        nxt_order = int(self.conn.execute("SELECT COALESCE(MAX(order_idx), 0) + 1 FROM jitjat_memories").fetchone()[0])
        mid = f"MEM-{hashlib.sha1(f'{nxt_order}:{sc}:{session_id}:{ek}:{anchored_store}:{time.time_ns()}'.encode()).hexdigest()[:12].upper()}"
        ents = _extract_entities(anchored_store)
        if speaker:
            ents = sorted(set(ents) | {speaker.strip().lower()})
        toks = max(6, len(anchored.strip()) // 4 + (len(event_date) // 4 if event_date else 0) + 2)
        dep_list = [d.strip().lower() for d in (depends_on or []) if d.strip()]
        tag_list = [t.strip().lower() for t in (tags or []) if t.strip()]

        superseded_ids, cascaded_ids = [], []
        tx_op = "ADD"
        if ek and polarity >= 0:
            old_rows = self.conn.execute(
                "SELECT mem_id, verification_status, evidence_count, retention_protected FROM jitjat_memories "
                "WHERE scope = ? AND entity_key = ? AND status = 'ACTIVE' AND polarity >= 0",
                (sc, ek),
            ).fetchall()
            # Evidence-Gated Capability-Preserving Retention (CPE):
            # Block low-evidence or unverified updates from silently degrading verified protected memories.
            if old_rows and not force_overwrite:
                protected_old = [
                    r for r in old_rows
                    if r[1] == "VERIFIED" and (int(r[3]) == 1 or int(r[2]) >= 3)
                    and (ver != "VERIFIED" or ev_w < int(r[2]))
                ]
                if protected_old:
                    prot_ids = [r[0] for r in protected_old]
                    self._log_tx(sc, "RETENTION_GUARD_BLOCKED", ek, prot_ids, f"incoming_ver={ver},incoming_ev={ev_w}")
                    self.conn.commit()
                    return {
                        "mem_id": prot_ids[0], "scope": sc, "op": "RETENTION_PROTECTED",
                        "anchored_text": anchored_store, "entity_key": ek,
                        "superseded_ids": [], "cascaded_invalidations": [],
                        "protected_ids": prot_ids, "retention_blocked": True,
                    }
            if old_rows:
                tx_op = "UPDATE"
            for old_id, _, _, _ in old_rows:
                self.conn.execute("UPDATE jitjat_memories SET status = 'SUPERSEDED', superseded_by = ?, valid_until = ? WHERE mem_id = ?", (mid, now, old_id))
                self.conn.execute("DELETE FROM jitjat_fts WHERE mem_id = ?", (old_id,))
                superseded_ids.append(old_id)
            if old_rows and cascade_on_update:
                cascaded_ids = self.invalidate_cascade(ek, scope=sc, reason=f"SUPERSEDED_BY:{mid}", _commit=False)

        emb_blob = None
        vec_arr = self._encode_texts([self._clean_for_embed(text.strip(), speaker, event_date, include_date=(self._embed_fn is not None))])
        if vec_arr is not None and len(vec_arr) == 1:
            emb_blob = vec_arr[0].astype(np.float32).tobytes()

        self.conn.execute(
            "INSERT INTO jitjat_memories VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', '', ?, 0, 0, ?, ?, ?)",
            (
                mid, sc, text.strip(), anchored_store, speaker, session_id, event_date, ek, source_id,
                json.dumps(dep_list), json.dumps(ents), json.dumps(tag_list), kind, int(polarity),
                ver, modality, media_uri, evidence_span, toks, nxt_order, now, emb_blob, ev_w, prot_flag,
            ),
        )
        if ver != "REFUTED":
            self.conn.execute(
                "INSERT INTO jitjat_fts (mem_id, scope, anchored_text, speaker, event_date, entity_key, tags) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (mid, sc, anchored_store, speaker, event_date, ek, " ".join(tag_list)),
            )
        for e in ents:
            self.conn.execute("INSERT OR IGNORE INTO jitjat_entity_links VALUES (?, ?, ?)", (sc, e, mid))
        for dep_ek in dep_list:
            self.conn.execute("INSERT OR IGNORE INTO jitjat_dependencies VALUES (?, ?, ?)", (sc, dep_ek, mid))
        for sid in (set(derived_from_sources or []) | ({source_id} if source_id else set())):
            self.conn.execute("INSERT OR IGNORE INTO jitjat_source_provenance VALUES (?, ?)", (sid, mid))

        self._log_tx(sc, tx_op, ek, [mid] + superseded_ids + cascaded_ids, f"kind={kind},ver={ver}")
        self.conn.commit()
        return {
            "mem_id": mid, "scope": sc, "op": tx_op, "anchored_text": anchored_store,
            "entity_key": ek, "superseded_ids": superseded_ids, "cascaded_invalidations": cascaded_ids,
        }

    def remember_batch(self, items: list[dict], *, scope: str = "default") -> list[str]:
        if not items:
            return []
        now = int(time.time())
        sc = scope.strip().lower() or "default"
        nxt_order = int(self.conn.execute("SELECT COALESCE(MAX(order_idx), 0) FROM jitjat_memories").fetchone()[0])
        prepared, embed_texts = [], []
        for idx_i, it in enumerate(items, 1):
            txt = str(it.get("text", "")).strip()
            edate = str(it.get("event_date", ""))
            spk = str(it.get("speaker", ""))
            sid = str(it.get("session_id", "default"))
            ek = str(it.get("entity_key", "")).strip().lower()
            src_id = str(it.get("source_id", ""))
            kind = str(it.get("kind", "VERBATIM"))
            pol = int(it.get("polarity", 1))
            tags = [t.strip().lower() for t in (it.get("tags") or []) if str(t).strip()]
            anc = anchor_exact_calendar(txt, edate) if edate else txt
            anc_store = f"[SPEAKER: {spk}] {anc}" if (spk and f"[SPEAKER: {spk}]" not in anc) else anc
            order_i = nxt_order + idx_i
            mid = f"MEM-{hashlib.sha1(f'{order_i}:{sc}:{sid}:{ek}:{anc_store[:120]}'.encode()).hexdigest()[:12].upper()}"
            ents = _extract_entities(anc_store)
            if spk:
                ents = sorted(set(ents) | {spk.strip().lower()})
            toks = max(6, len(anc) // 4 + (len(edate) // 4 if edate else 0) + 2)
            prepared.append((mid, sc, txt, anc_store, spk, sid, edate, ek, src_id, ents, tags, kind, pol, toks, order_i))
            embed_texts.append(self._clean_for_embed(txt, spk, edate, include_date=(self._embed_fn is not None)))

        vecs = self._encode_texts(embed_texts)
        mem_rows, fts_rows, ent_rows = [], [], []
        for i, p in enumerate(prepared):
            mid, sc, txt, anc_store, spk, sid, edate, ek, src_id, ents, tags, kind, pol, toks, order_i = p
            eblob = vecs[i].astype(np.float32).tobytes() if (vecs is not None and i < len(vecs)) else None
            mem_rows.append((
                mid, sc, txt, anc_store, spk, sid, edate, ek, src_id, "[]",
                json.dumps(ents), json.dumps(tags), kind, pol, "VERIFIED", "text", "", "",
                toks, order_i, "ACTIVE", "", now, 0, 0, eblob, 1, 1 if pol < 0 else 0,
            ))
            fts_rows.append((mid, sc, anc_store, spk, edate, ek, " ".join(tags)))
            for e in ents:
                ent_rows.append((sc, e, mid))

        self.conn.executemany("INSERT INTO jitjat_memories VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", mem_rows)
        self.conn.executemany("INSERT INTO jitjat_fts (mem_id, scope, anchored_text, speaker, event_date, entity_key, tags) VALUES (?, ?, ?, ?, ?, ?, ?)", fts_rows)
        if ent_rows:
            self.conn.executemany("INSERT OR IGNORE INTO jitjat_entity_links VALUES (?, ?, ?)", ent_rows)
        self._log_tx(sc, "BATCH_ADD", "", [p[0] for p in prepared[:5]], f"count={len(prepared)}")
        self.conn.commit()
        return [p[0] for p in prepared]

    def pin_invariant(self, rule_text: str, *, scope: str = "default", entity_key: str = "", tags: list[str] | None = None) -> dict:
        return self.remember(
            rule_text, scope=scope, session_id="INVARIANT",
            entity_key=entity_key or f"inv_{hashlib.sha1(rule_text.encode()).hexdigest()[:8]}",
            tags=(tags or []) + ["invariant", "policy"], kind="INVARIANT", polarity=-1,
            cascade_on_update=False, evidence_weight=5, protect_retention=True,
        )

    def record_procedural_trajectory(
        self,
        goal: str,
        steps: list[str],
        *,
        scope: str = "default",
        entity_key: str = "",
        macro_id: str = "",
        verified: bool = True,
        evidence_weight: int = 3,
        tags: list[str] | None = None,
        baseline_score: float | None = None,
        candidate_score: float | None = None,
    ) -> dict:
        """Record a distilled procedural tool chain protected by CPE and Skill-V Evidence Gate when verified."""
        clean_steps = [str(s).strip() for s in steps if str(s).strip()]
        chain_str = " -> ".join(clean_steps)
        ek = entity_key or f"proc_{hashlib.sha1(f'{goal}:{chain_str}'.encode()).hexdigest()[:10]}"
        if baseline_score is not None and candidate_score is not None and float(candidate_score) < float(baseline_score):
            self._log_tx(scope.strip().lower() or "default", "SKILL_V_GATE_BLOCKED", ek, [], f"cand={candidate_score}<base={baseline_score}")
            self.conn.commit()
            return {"mem_id": "", "scope": scope, "op": "SKILL_V_GATE_BLOCKED", "entity_key": ek, "gate_blocked": True}
        summary = f"PROCEDURAL ({macro_id or 'CHAIN'}): {goal.strip()} | Steps: {chain_str}"
        payload = json.dumps({
            "goal": goal.strip(), "steps": clean_steps, "macro_id": macro_id,
            "verified": bool(verified), "candidate_score": candidate_score,
        })
        return self.remember(
            summary,
            scope=scope,
            session_id=macro_id or "PROCEDURAL",
            entity_key=ek,
            tags=list(dict.fromkeys((tags or []) + ["procedural", "trajectory"] + ([macro_id.lower()] if macro_id else []))),
            kind="PROCEDURAL",
            polarity=1,
            verification_status="VERIFIED" if verified else "UNVERIFIED",
            evidence_span=payload,
            evidence_weight=max(1, int(evidence_weight)),
            protect_retention=bool(verified),
        )

    def consolidate_memscenes(self, *, scope: str = "default", min_items: int = 2) -> dict:
        """
        MemScene Consolidation (Evidence-vs-Belief separation):
        Groups active raw evidence memories by shared entity into compact derived `MEMSCENE` beliefs
        linked via `depends_on` so superseding or forgetting any raw evidence cascade-invalidates the
        derived MemScene with zero ghosts.
        """
        sc = scope.strip().lower() or "default"
        rows = self.conn.execute(
            "SELECT mem_id, text, session_id, event_date, entity_key, entities_json "
            "FROM jitjat_memories WHERE scope=? AND status='ACTIVE' AND polarity >= 0 AND kind IN ('VERBATIM', 'MEMCELL') "
            "ORDER BY order_idx ASC",
            (sc,),
        ).fetchall()
        skip_ents = {
            "user", "assistant", "january", "february", "march", "april", "may", "june",
            "july", "august", "september", "october", "november", "december",
        }
        by_ent: dict[str, list[tuple]] = {}
        for r in rows:
            ents = [str(e).lower() for e in json.loads(r[5] or "[]") if str(e).lower() not in skip_ents]
            keys = ents if ents else ([str(r[4]).lower()] if r[4] else [str(r[2]).lower()])
            for k_e in keys:
                if k_e:
                    by_ent.setdefault(k_e, []).append(r)

        created_scenes = []
        for ent, group in by_ent.items():
            if len(group) < int(min_items):
                continue
            dep_keys = sorted({str(r[4]).strip().lower() for r in group if str(r[4]).strip()})
            src_ids = [str(r[0]) for r in group]
            sessions = sorted({str(r[2]) for r in group})
            snippets = [re.sub(r"\s+", " ", str(r[1])).strip()[:110] for r in group[:5]]
            scene_text = (
                f"MEMSCENE [{ent}] ({len(group)} evidence items across {len(sessions)} sessions): "
                + " | ".join(snippets)
            )
            scene_ek = f"memscene:{ent}"
            res = self.remember(
                scene_text,
                scope=sc,
                session_id="MEMSCENE",
                entity_key=scene_ek,
                depends_on=dep_keys,
                derived_from_sources=src_ids,
                tags=["memscene", "derived_belief", ent],
                kind="MEMSCENE",
                polarity=1,
                verification_status="VERIFIED",
                evidence_span=json.dumps({"entity": ent, "evidence_count": len(group), "sessions": sessions, "source_mem_ids": src_ids}),
                evidence_weight=len(group),
                protect_retention=False,
                force_overwrite=True,
            )
            created_scenes.append({"mem_id": res["mem_id"], "entity": ent, "evidence_count": len(group), "depends_on": dep_keys})
        return {"scope": sc, "scenes_created": len(created_scenes), "scenes": created_scenes}

    def reflect_reconstructive_recall(
        self,
        query: str,
        *,
        scope: str = "default",
        query_date: str = "",
        budget_tokens: int = 850,
    ) -> dict:
        """
        Evidence-vs-Belief Reflect pass with sufficiency check + 2nd-hop reconstructive recall
        for counting / multi-session synthesis queries while staying strictly within `budget_tokens`.
        """
        primary = self.recall(query, scope=scope, query_date=query_date, budget_tokens=budget_tokens)
        q_low = (query or "").lower()
        needs_multi_hop = any(k in q_low for k in ("how many", "all ", "compare", "list ", "every ", "different ", "total ", "across "))
        if not needs_multi_hop or primary["tokens_used"] >= int(0.88 * budget_tokens):
            primary["reflect_second_hop"] = False
            return primary

        # 2nd-hop reconstructive expansion using entities discovered in primary evidence + MemScene beliefs
        sc = scope.strip().lower() or "default"
        seen_ids = {m["id"] for m in primary["memories"]}
        seed_ents = set(_extract_entities(query))
        for m in primary["memories"][:4]:
            seed_ents.update(_extract_entities(m.get("text", "")))
        if not seed_ents:
            primary["reflect_second_hop"] = False
            return primary

        hop_query = query + " " + " ".join(sorted(seed_ents)[:6])
        cands2, _ = self._retrieve_ranked(hop_query, scope=sc, query_date=query_date, include_invariants=False)
        extra_lines, extra_mems = [], []
        used_tok = int(primary["tokens_used"])
        for c in cands2:
            if c["id"] in seen_ids:
                continue
            c.pop("_vec", None)
            line = self._format_context_line(c)
            ltok = max(1, len(line) // 4)
            if used_tok + ltok > budget_tokens:
                continue
            extra_lines.append(line)
            extra_mems.append(c)
            seen_ids.add(c["id"])
            used_tok += ltok
            if len(extra_mems) >= 3:
                break

        if extra_mems:
            primary["memories"] = primary["memories"] + extra_mems
            primary["context_block"] = (primary["context_block"] + "\n" + "\n".join(extra_lines)).strip()
            primary["tokens_used"] = max(1, len(primary["context_block"]) // 4)
            primary["reflect_second_hop"] = True
            primary["reflect_added_count"] = len(extra_mems)
        else:
            primary["reflect_second_hop"] = False
            primary["reflect_added_count"] = 0
        return primary

    def enforce_procedural_ratchet(self, *, scope: str = "default", max_active_procedural: int = 20, min_evidence: int = 2) -> dict:
        """Ratchet Anti-Drift: enforce bounded active cap on procedural skills and retire low-evidence drift."""
        now = int(time.time())
        sc = scope.strip().lower() or "default"
        rows = self.conn.execute(
            "SELECT mem_id, evidence_count, access_count, order_idx FROM jitjat_memories "
            "WHERE scope=? AND status='ACTIVE' AND kind='PROCEDURAL' ORDER BY evidence_count DESC, access_count DESC, order_idx DESC",
            (sc,),
        ).fetchall()
        retired = []
        kept = 0
        for mid, ev_cnt, acc_cnt, _ in rows:
            if int(ev_cnt) < int(min_evidence) or kept >= int(max_active_procedural):
                self.conn.execute("UPDATE jitjat_memories SET status='RATCHET_RETIRED', valid_until=? WHERE mem_id=?", (now, mid))
                self.conn.execute("DELETE FROM jitjat_fts WHERE mem_id=?", (mid,))
                retired.append(mid)
            else:
                kept += 1
        if retired:
            self._log_tx(sc, "RATCHET_RETIRE", "procedural", retired, f"cap={max_active_procedural},min_ev={min_evidence}")
            self.conn.commit()
        return {"scope": sc, "active_procedural_kept": kept, "retired_count": len(retired), "retired_ids": retired}

    def recall_procedural(self, query: str, *, scope: str = "default", limit: int = 5) -> list[dict]:
        """Retrieve verified procedural trajectories ranked by hybrid relevance and evidence weight."""
        cands, _ = self._retrieve_ranked(query, scope=scope, include_invariants=False)
        procs = [c for c in cands if c.get("kind") == "PROCEDURAL" and c.get("verification_status") == "VERIFIED"]
        for p in procs:
            p.pop("_vec", None)
        procs.sort(key=lambda c: -(float(c["score"]) + 0.05 * math.log1p(int(c.get("evidence_count", 1)))))
        return procs[:max(1, int(limit))]

    def record_inhibitory_scar(
        self,
        rule_text: str,
        *,
        scope: str = "default",
        entity_key: str = "",
        trigger_context: str = "",
        bad_action: str = "",
        safe_alternative: str = "",
        tags: list[str] | None = None,
    ) -> dict:
        """Pin a polarity = -1 inhibitory scar with structured hard-negative contrastive metadata."""
        payload = json.dumps({
            "trigger_context": trigger_context.strip(),
            "bad_action": bad_action.strip(),
            "safe_alternative": safe_alternative.strip(),
        })
        ek = entity_key or f"scar_{hashlib.sha1(f'{rule_text}:{bad_action}'.encode()).hexdigest()[:10]}"
        return self.remember(
            rule_text.strip(),
            scope=scope,
            session_id="INHIBITORY_SCAR",
            entity_key=ek,
            tags=list(dict.fromkeys((tags or []) + ["scar", "inhibitory", "hard_negative"])),
            kind="SCAR",
            polarity=-1,
            verification_status="VERIFIED",
            evidence_span=payload,
            evidence_weight=5,
            protect_retention=True,
            cascade_on_update=False,
        )

    def export_contrastive_jsonl(self, output_path: str | Path | None = None, *, scope: str | None = None) -> list[dict]:
        """Export verified positive procedural trajectories and polarity = -1 inhibitory scars as contrastive JSONL."""
        sql = (
            "SELECT mem_id, scope, text, kind, polarity, verification_status, evidence_span, evidence_count, entity_key "
            "FROM jitjat_memories WHERE status = 'ACTIVE' AND verification_status = 'VERIFIED' "
            "AND (kind = 'PROCEDURAL' OR polarity < 0)"
        )
        params: tuple = ()
        if scope:
            sql += " AND scope = ?"
            params = (scope.strip().lower(),)
        sql += " ORDER BY order_idx ASC"
        rows = self.conn.execute(sql, params).fetchall()
        records: list[dict] = []
        for mid, sc, txt, kind, pol, ver, ev_span, ev_cnt, ek in rows:
            meta = {}
            if ev_span:
                try:
                    meta = json.loads(ev_span)
                except Exception:
                    meta = {}
            if int(pol) < 0:
                records.append({
                    "record_type": "HARD_NEGATIVE_SCAR",
                    "mem_id": mid,
                    "scope": sc,
                    "entity_key": ek,
                    "polarity": int(pol),
                    "evidence_count": int(ev_cnt),
                    "prompt": meta.get("trigger_context") or txt,
                    "chosen": meta.get("safe_alternative") or txt,
                    "rejected": meta.get("bad_action") or f"VIOLATION: {txt}",
                })
            else:
                records.append({
                    "record_type": "POSITIVE_TRAJECTORY",
                    "mem_id": mid,
                    "scope": sc,
                    "entity_key": ek,
                    "polarity": int(pol),
                    "evidence_count": int(ev_cnt),
                    "prompt": meta.get("goal") or txt,
                    "chosen": " -> ".join(meta.get("steps", [])) if meta.get("steps") else txt,
                    "rejected": "",
                    "macro_id": meta.get("macro_id", ""),
                })
        if output_path is not None:
            p = Path(output_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("\n".join(json.dumps(r, ensure_ascii=True) for r in records) + ("\n" if records else ""), encoding="utf-8")
        return records

    def set_verification_status(self, mem_id: str, status: str) -> dict:
        st = status.strip().upper()
        if st not in ("VERIFIED", "UNVERIFIED", "REFUTED"):
            raise ValueError(f"Invalid verification status: {status}")
        row = self.conn.execute("SELECT scope, entity_key FROM jitjat_memories WHERE mem_id = ?", (mem_id,)).fetchone()
        if not row:
            return {"updated": False, "mem_id": mem_id}
        self.conn.execute("UPDATE jitjat_memories SET verification_status = ? WHERE mem_id = ?", (st, mem_id))
        if st == "REFUTED":
            self.conn.execute("DELETE FROM jitjat_fts WHERE mem_id = ?", (mem_id,))
        self._log_tx(row[0], "VERIFY_STATUS", row[1], [mem_id], f"status={st}")
        self.conn.commit()
        return {"updated": True, "mem_id": mem_id, "verification_status": st}

    def forget(self, entity_key: str, *, scope: str = "default", cascade: bool = True) -> dict:
        now = int(time.time())
        sc = scope.strip().lower() or "default"
        ek = entity_key.strip().lower()
        rows = self.conn.execute("SELECT mem_id FROM jitjat_memories WHERE scope = ? AND entity_key = ? AND status = 'ACTIVE'", (sc, ek)).fetchall()
        deleted = []
        for (mid,) in rows:
            self.conn.execute("UPDATE jitjat_memories SET status = 'DELETED', valid_until = ? WHERE mem_id = ?", (now, mid))
            self.conn.execute("DELETE FROM jitjat_fts WHERE mem_id = ?", (mid,))
            deleted.append(mid)
        cascaded = self.invalidate_cascade(ek, scope=sc, reason="PARENT_FORGOTTEN", _commit=False) if cascade else []
        self._log_tx(sc, "DELETE", ek, deleted + cascaded, f"cascade={cascade}")
        self.conn.commit()
        return {"scope": sc, "entity_key": ek, "deleted_ids": deleted, "cascaded_invalidations": cascaded}

    def withdraw_source(self, source_id: str, *, scope: str = "default", cascade: bool = True) -> dict:
        now = int(time.time())
        sc = scope.strip().lower() or "default"
        self.conn.execute("UPDATE jitjat_raw_sources SET status = 'WITHDRAWN' WHERE source_id = ? AND scope = ?", (source_id, sc))
        linked = self.conn.execute(
            "SELECT m.mem_id, m.entity_key FROM jitjat_source_provenance p "
            "JOIN jitjat_memories m ON m.mem_id = p.mem_id WHERE p.source_id = ? AND m.scope = ? AND m.status = 'ACTIVE'",
            (source_id, sc),
        ).fetchall()
        withdrawn_ids, cascaded_ids = [], []
        for mid, ek in linked:
            self.conn.execute("UPDATE jitjat_memories SET status = 'SOURCE_WITHDRAWN', superseded_by = ?, valid_until = ? WHERE mem_id = ?", (f"WITHDRAWN:{source_id}"[:64], now, mid))
            self.conn.execute("DELETE FROM jitjat_fts WHERE mem_id = ?", (mid,))
            withdrawn_ids.append(mid)
            if cascade and ek:
                cascaded_ids.extend(self.invalidate_cascade(ek, scope=sc, reason=f"SOURCE_WITHDRAWN:{source_id}", _commit=False))
        self._log_tx(sc, "WITHDRAW_SOURCE", source_id, withdrawn_ids + cascaded_ids, "source_lineage_purge")
        self.conn.commit()
        return {"scope": sc, "source_id": source_id, "withdrawn_mem_ids": withdrawn_ids, "cascaded_invalidations": cascaded_ids}

    def invalidate_cascade(self, parent_entity_key: str, *, scope: str = "default", reason: str = "CASCADE_UPDATE", _commit: bool = True) -> list[str]:
        now = int(time.time())
        sc = scope.strip().lower() or "default"
        visited_keys = {parent_entity_key.strip().lower()}
        queue = [parent_entity_key.strip().lower()]
        invalidated = []
        while queue:
            pek = queue.pop(0)
            children = self.conn.execute("SELECT child_mem_id FROM jitjat_dependencies WHERE scope = ? AND parent_entity_key = ?", (sc, pek)).fetchall()
            for (cmid,) in children:
                row = self.conn.execute("SELECT entity_key, status FROM jitjat_memories WHERE mem_id = ?", (cmid,)).fetchone()
                if not row or row[1] != "ACTIVE":
                    continue
                self.conn.execute("UPDATE jitjat_memories SET status = 'CASCADE_INVALIDATED', superseded_by = ?, valid_until = ? WHERE mem_id = ?", (reason[:64], now, cmid))
                self.conn.execute("DELETE FROM jitjat_fts WHERE mem_id = ?", (cmid,))
                invalidated.append(cmid)
                child_ek = row[0]
                if child_ek and child_ek not in visited_keys:
                    visited_keys.add(child_ek)
                    queue.append(child_ek)
        if _commit:
            self.conn.commit()
        return invalidated

    def _score_single_query(
        self,
        q_text: str,
        sc: str,
        row_by_id: dict,
        vec_ids: list[str],
        M_mat: np.ndarray | None,
        n_active: int,
        top_k_pool: int,
    ) -> tuple[dict[str, float], dict[str, int], dict[str, float], dict[str, int], dict[str, float], dict[str, float]]:
        q_terms = [w for w in TOKEN_RE.findall(q_text.lower()) if len(w) >= 2]
        sig_terms = [t for t in q_terms if t not in FTS_STOPWORDS] or q_terms
        sig_unique = list(dict.fromkeys(sig_terms))
        bigrams = [f"{sig_terms[i]} {sig_terms[i+1]}" for i in range(len(sig_terms) - 1)]

        fts_ranks: dict[str, int] = {}
        fts_raw: dict[str, float] = {}
        if sig_unique:
            fts_q = " OR ".join(f'"{t}"' for t in sig_unique[:24])
            try:
                rows_fts = self.conn.execute(
                    "SELECT mem_id, -bm25(jitjat_fts) AS rel FROM jitjat_fts WHERE scope = ? AND jitjat_fts MATCH ? ORDER BY rel DESC LIMIT ?",
                    (sc, fts_q, top_k_pool),
                ).fetchall()
                for rank_i, (mid, rel) in enumerate(rows_fts, 1):
                    fts_ranks[mid] = rank_i
                    fts_raw[mid] = max(0.0, float(rel))
            except sqlite3.OperationalError:
                pass

        is_neural = self._embed_fn is not None
        dense_scores: dict[str, float] = {}
        dense_ranks: dict[str, int] = {}
        dense_z: dict[str, float] = {}
        dense_norm: dict[str, float] = {}
        dense_sharpness = 0.0
        if M_mat is not None and len(vec_ids) > 0:
            q_vec_arr = self._encode_texts([q_text])
            if q_vec_arr is not None and len(q_vec_arr) == 1 and q_vec_arr.shape[1] == M_mat.shape[1]:
                sims = M_mat @ q_vec_arr[0]
                med_s = float(np.median(sims))
                std_s = float(np.std(sims)) + 1e-4
                min_s = float(np.min(sims))
                max_s = float(np.max(sims))
                span_s = max(1e-5, max_s - min_s)
                order = np.argsort(-sims)[:top_k_pool]
                if len(order) > 0:
                    top_z = (float(sims[order[0]]) - med_s) / std_s
                    if is_neural:
                        dense_sharpness = min(1.0, max(0.75, (top_z - 0.5) / 3.0))
                    else:
                        # Sharpness in [0.25, 1.0]: high when semantic peak stands far above corpus median!
                        dense_sharpness = min(1.0, max(0.25, (top_z - 1.5) / 4.0))
                z_floor = 0.0 if is_neural else 0.35
                for r_i, idx in enumerate(order, 1):
                    sv = float(sims[idx])
                    if sv > med_s + z_floor * std_s or (is_neural and r_i <= 40):
                        mid = vec_ids[idx]
                        dense_scores[mid] = sv
                        dense_ranks[mid] = r_i
                        dense_z[mid] = max(0.0, (sv - med_s) / std_s)
                        dense_norm[mid] = (sv - min_s) / span_s

        # IDF-gated rare-entity boost (high-frequency speakers >15% get mild tie-break only)
        q_ents = _extract_entities(q_text)
        ent_boost: dict[str, float] = {}
        speaker_ents: set[str] = set()
        for ent in q_ents:
            mids_e = [
                r[0] for r in self.conn.execute(
                    "SELECT l.mem_id FROM jitjat_entity_links l JOIN jitjat_memories m ON m.mem_id = l.mem_id "
                    "WHERE l.scope = ? AND l.entity = ? AND m.status = 'ACTIVE' AND m.verification_status != 'REFUTED'",
                    (sc, ent),
                ).fetchall()
            ]
            df = len(mids_e)
            if df == 0:
                continue
            if (df / n_active) > 0.15:
                speaker_ents.add(ent)
            else:
                idf_w = min(0.18, 0.035 * math.log((n_active + 1.0) / (df + 0.5)))
                for mid in mids_e[:30]:
                    ent_boost[mid] = ent_boost.get(mid, 0.0) + idf_w

        # Z-score calibrated BM25 + z-score calibrated Dense + weighted RRF!
        fts_vals = list(fts_raw.values())
        fts_med = float(np.median(fts_vals)) if fts_vals else 0.0
        fts_max = max(fts_vals) if fts_vals else 1.0
        fts_sharpness = min(1.0, max(0.30, (fts_max / max(0.5, fts_med + 1.0)) / 3.0)) if fts_vals else 0.0
        max_dz = max(dense_z.values()) if dense_z else 1.0

        # Dynamically balance lexical vs dense: neural embedders get balanced high-capacity dense weight,
        # while static CPU vectors remain margin-gated behind Porter-stemmed BM25.
        if is_neural:
            w_lex = 0.34 * (0.60 + 0.40 * fts_sharpness)
            w_vec = 0.66 * max(0.55, dense_sharpness)
        else:
            w_lex = 0.62 * (0.65 + 0.35 * fts_sharpness)
            w_vec = 0.38 * dense_sharpness
        w_sum = max(1e-5, w_lex + w_vec)
        w_lex /= w_sum
        w_vec /= w_sum

        first_person_q = bool(re.search(r"\b(?:i|my|me|mine|i've|i'm|i'd)\b", q_text.lower()))
        scores: dict[str, float] = {}
        cand_ids = set(fts_ranks.keys()) | set(dense_ranks.keys()) | set(ent_boost.keys())
        for mid in cand_ids:
            r = row_by_id.get(mid)
            if r is None:
                continue
            txt_low = r[1].lower()
            s_fts = (0.50 * (fts_raw[mid] / max(1e-5, fts_max)) + 0.50 * (25.0 / (25.0 + fts_ranks[mid]))) if mid in fts_ranks else 0.0
            if mid in dense_ranks:
                if is_neural:
                    s_vec = 0.70 * dense_norm[mid] + 0.30 * (20.0 / (20.0 + dense_ranks[mid]))
                else:
                    s_vec = 0.50 * (dense_z[mid] / max(1e-5, max_dz)) + 0.50 * (25.0 / (25.0 + dense_ranks[mid]))
            else:
                s_vec = 0.0
            # Smooth consensus bonus when BOTH lexical and dense independently retrieve the same record
            if mid in fts_ranks and mid in dense_ranks:
                agree_b = (0.09 * min(s_fts, s_vec)) if is_neural else (0.10 if (fts_ranks[mid] <= 20 and dense_ranks[mid] <= 20) else 0.0)
            else:
                agree_b = 0.0
            bg_b = min(0.08 if is_neural else 0.14, (0.04 if is_neural else 0.07) * sum(1 for bg in bigrams if bg in txt_low))
            spk_b = 0.035 if (speaker_ents and any(se in txt_low for se in speaker_ents)) else 0.0
            fp_b = 0.04 if (first_person_q and str(r[2]).strip().lower() == "user") else 0.0
            eb = min(0.16, ent_boost.get(mid, 0.0)) if is_neural else ent_boost.get(mid, 0.0)
            scores[mid] = w_lex * s_fts + w_vec * s_vec + agree_b + eb + bg_b + spk_b + fp_b

        return scores, fts_ranks, fts_raw, dense_ranks, dense_scores, ent_boost

    def _retrieve_ranked(
        self,
        query: str,
        *,
        scope: str = "default",
        query_date: str = "",
        include_invariants: bool = True,
        top_k_pool: int = 180,
    ) -> tuple[list[dict], dict]:
        sc = scope.strip().lower() or "default"
        eff_query = anchor_exact_calendar(query, query_date) if query_date else query
        now = int(time.time())

        active_rows = self.conn.execute(
            "SELECT mem_id, anchored_text, speaker, session_id, event_date, entity_key, source_id, kind, polarity, "
            "verification_status, modality, media_uri, evidence_span, tokens, order_idx, valid_from, access_count, "
            "embedding_blob, evidence_count, retention_protected "
            "FROM jitjat_memories WHERE scope = ? AND status = 'ACTIVE' AND verification_status != 'REFUTED'",
            (sc,),
        ).fetchall()
        n_active = max(1, len(active_rows))

        row_by_id = {}
        vec_ids, vec_list = [], []
        for r in active_rows:
            mid = r[0]
            row_by_id[mid] = r
            if r[17]:
                vec_ids.append(mid)
                vec_list.append(np.frombuffer(r[17], dtype=np.float32))
        M_mat = np.vstack(vec_list) if vec_list else None

        scores, fts_ranks, fts_raw, dense_ranks, dense_scores, ent_boost = self._score_single_query(
            eff_query, sc, row_by_id, vec_ids, M_mat, n_active, top_k_pool
        )

        # Zero-LLM Comparative Sub-Clause Coverage: if query compares 2 events ("between A and B" / "A or B"),
        # score each sub-clause independently and blend max(main, 0.92 * sub_score) so both events surface!
        sub_clauses = _extract_comparative_subclauses(query)
        for sub_q in sub_clauses:
            sub_eff = anchor_exact_calendar(sub_q, query_date) if query_date else sub_q
            s_sc, _, _, _, _, _ = self._score_single_query(sub_eff, sc, row_by_id, vec_ids, M_mat, n_active, top_k_pool=60)
            for mid, val in s_sc.items():
                boosted = 0.92 * val
                if mid not in scores or boosted > scores[mid]:
                    scores[mid] = boosted

        # Deterministic temporal date-window scoring (pure Python, zero LLM)
        q_window = extract_query_date_window(query, query_date)
        if q_window is not None:
            w_start, w_end = q_window
            for mid in list(scores.keys()):
                r = row_by_id.get(mid)
                if r is None or int(r[8]) < 0:
                    continue
                ev_d = parse_session_date(r[4])
                if ev_d is not None:
                    if w_start <= ev_d <= w_end:
                        scores[mid] += 0.14
                    else:
                        scores[mid] *= 0.88

        # Uncompressed Polarity -1 governing rules
        q_terms = [w for w in TOKEN_RE.findall(eff_query.lower()) if len(w) >= 2 and w not in FTS_STOPWORDS]
        if include_invariants:
            for mid, r in row_by_id.items():
                if int(r[8]) < 0 and (not q_terms or any(t in r[1].lower() for t in q_terms)):
                    scores[mid] = 5.0

        candidates = []
        for mid, raw_score in scores.items():
            r = row_by_id.get(mid)
            if r is None:
                continue
            pol = int(r[8])
            decay_mult = 1.0
            if pol >= 0 and self.decay_half_life_days > 0.0:
                age_days = max(0.0, (now - int(r[15])) / 86400.0)
                eff_hl = self.decay_half_life_days * (1.0 + 0.25 * math.log1p(int(r[16])))
                decay_mult = math.pow(0.5, age_days / max(0.1, eff_hl))
            final_score = raw_score * decay_mult
            vec_np = np.frombuffer(r[17], dtype=np.float32) if r[17] else None
            candidates.append({
                "id": mid, "text": r[1], "speaker": r[2], "session_id": r[3], "event_date": r[4],
                "entity_key": r[5], "source_id": r[6], "kind": r[7], "polarity": pol,
                "verification_status": r[9], "modality": r[10], "media_uri": r[11], "evidence_span": r[12],
                "tokens": int(r[13]), "order_idx": int(r[14]), "score": round(float(final_score), 5),
                "evidence_count": int(r[18]), "retention_protected": bool(r[19]),
                "channels": {
                    "fts_rank": fts_ranks.get(mid),
                    "fts_bm25": round(fts_raw.get(mid, 0.0), 4),
                    "dense_rank": dense_ranks.get(mid),
                    "dense_cosine": round(dense_scores.get(mid, 0.0), 4),
                    "idf_entity_boost": round(ent_boost.get(mid, 0.0), 4),
                    "decay_mult": round(decay_mult, 4),
                },
                "_vec": vec_np,
            })

        candidates.sort(key=lambda c: (-1 if c["polarity"] < 0 else 0, -c["score"]))
        excluded_counts = dict(self.conn.execute("SELECT status, COUNT(*) FROM jitjat_memories WHERE scope = ? AND status != 'ACTIVE' GROUP BY status", (sc,)).fetchall())
        refuted_cnt = self.conn.execute("SELECT COUNT(*) FROM jitjat_memories WHERE scope = ? AND status = 'ACTIVE' AND verification_status = 'REFUTED'", (sc,)).fetchone()[0]
        if refuted_cnt:
            excluded_counts["REFUTED"] = refuted_cnt

        meta = {"scope": sc, "embedder_backend": self.embedder_backend, "sqlite_vec": self.has_sqlite_vec, "excluded_inactive": excluded_counts, "sub_clauses": sub_clauses}
        return candidates, meta

    def rank_sessions(self, query: str, *, scope: str = "default", query_date: str = "", top_k_pool: int = 200) -> tuple[list[tuple[str, float]], list[dict]]:
        """De-duplicated session pooling: max(best_turn, overview) + mild bonus for a distinct second matching turn."""
        cands, _ = self._retrieve_ranked(query, scope=scope, query_date=query_date, include_invariants=False, top_k_pool=top_k_pool)
        turn_scs: dict[str, list[float]] = {}
        ov_scs: dict[str, float] = {}
        for c in cands:
            sid = c["session_id"]
            if c.get("kind") == "SESSION_OVERVIEW":
                ov_scs[sid] = max(ov_scs.get(sid, 0.0), float(c["score"]))
            else:
                turn_scs.setdefault(sid, []).append(float(c["score"]))
        all_sids = set(turn_scs.keys()) | set(ov_scs.keys())
        scored = []
        for sid in all_sids:
            ts = sorted(turn_scs.get(sid, []), reverse=True)
            best_t = ts[0] if ts else 0.0
            best_o = ov_scs.get(sid, 0.0)
            second_t = ts[1] if len(ts) > 1 else 0.0
            agg = max(best_t, best_o) + 0.05 * second_t + 0.04 * min(best_t, best_o)
            scored.append((sid, agg))
        scored.sort(key=lambda x: -x[1])
        return scored, cands

    def recall(
        self,
        query: str,
        *,
        scope: str = "default",
        query_date: str = "",
        budget_tokens: int = 850,
        max_per_session: int = 2,
        max_items: int = 10,
        include_invariants: bool = True,
        hydrate_sources: bool = False,
        min_score: float = 0.08,
    ) -> dict:
        t0 = time.perf_counter()
        cands, meta = self._retrieve_ranked(query, scope=scope, query_date=query_date, include_invariants=include_invariants)
        if not cands:
            return {
                "query": query, "scope": meta["scope"], "memories": [],
                "context_block": "[MEMORY: ABSENT — No active matching records in this scope.]",
                "abstain_recommended": True, "tokens_used": 0,
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2), "meta": meta,
            }

        non_inv = [c for c in cands if c["polarity"] >= 0]
        vecs = np.vstack([c["_vec"] for c in non_inv]) if (non_inv and all(c["_vec"] is not None for c in non_inv)) else None
        packed = select_budgeted_context(cands, budget_tokens=budget_tokens, max_per_session=max_per_session, max_items=max_items, embeddings=vecs)
        for m in packed:
            m.pop("_vec", None)
            self.conn.execute("UPDATE jitjat_memories SET access_count = access_count + 1 WHERE mem_id = ?", (m["id"],))
        self.conn.commit()

        hydrated_sources = {}
        if hydrate_sources:
            sids = sorted({m["source_id"] for m in packed if m.get("source_id")})
            if sids:
                ph = ",".join("?" for _ in sids)
                for sid, rtxt in self.conn.execute(f"SELECT source_id, raw_text FROM jitjat_raw_sources WHERE status = 'ACTIVE' AND source_id IN ({ph})", sids).fetchall():
                    hydrated_sources[sid] = rtxt

        max_non_inv = max((m["score"] for m in packed if m["polarity"] >= 0), default=0.0)
        abstain = (not packed) or (max_non_inv < min_score and not any(m["polarity"] < 0 for m in packed))

        lines = []
        if abstain:
            lines.append("[MEMORY: LOW CONFIDENCE — Verify strictly; do not fabricate unsupported facts.]")
        for m in packed:
            line = self._format_context_line(m)
            if hydrate_sources and m.get("source_id") in hydrated_sources:
                line += f"\n  [SOURCE {m['source_id']}]: {hydrated_sources[m['source_id']][:500]}"
            lines.append(line)

        context_block = "\n".join(lines)
        tokens_used = max(1, len(context_block) // 4) if packed else 0
        return {
            "query": query, "scope": meta["scope"], "memories": packed, "context_block": context_block,
            "abstain_recommended": abstain, "tokens_used": tokens_used,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2), "meta": meta,
        }

    def trace_recall(self, query: str, *, scope: str = "default", query_date: str = "", budget_tokens: int = 850) -> dict:
        t0 = time.perf_counter()
        cands, meta = self._retrieve_ranked(query, scope=scope, query_date=query_date)
        res = self.recall(query, scope=scope, query_date=query_date, budget_tokens=budget_tokens)
        sel_ids = {m["id"] for m in res["memories"]}
        return {
            "query": query, "scope": meta["scope"], "embedder_backend": meta["embedder_backend"],
            "sqlite_vec_loaded": meta["sqlite_vec"], "excluded_inactive_counts": meta["excluded_inactive"],
            "sub_clauses": meta["sub_clauses"], "selected_count": len(res["memories"]),
            "tokens_used": res["tokens_used"], "abstain_recommended": res["abstain_recommended"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "candidates": [
                {"mem_id": c["id"], "selected": c["id"] in sel_ids, "score": c["score"], "polarity": c["polarity"], "entity_key": c["entity_key"], "channels": c["channels"], "preview": c["text"][:100]}
                for c in cands[:15]
            ],
        }

    def export_portable_snapshot(self, *, scope: str | None = None) -> dict:
        if scope:
            rows = self.conn.execute("SELECT mem_id, scope, text, speaker, session_id, event_date, entity_key, source_id, depends_on_json, tags_json, kind, polarity, verification_status FROM jitjat_memories WHERE status='ACTIVE' AND scope=? ORDER BY order_idx ASC", (scope.strip().lower(),)).fetchall()
        else:
            rows = self.conn.execute("SELECT mem_id, scope, text, speaker, session_id, event_date, entity_key, source_id, depends_on_json, tags_json, kind, polarity, verification_status FROM jitjat_memories WHERE status='ACTIVE' ORDER BY order_idx ASC").fetchall()
        return {
            "schema": "jitjat-portable-v9.0",
            "records": [
                {"mem_id": r[0], "scope": r[1], "text": r[2], "speaker": r[3], "session_id": r[4], "event_date": r[5], "entity_key": r[6], "source_id": r[7], "depends_on": json.loads(r[8]), "tags": json.loads(r[9]), "kind": r[10], "polarity": r[11], "verification_status": r[12]}
                for r in rows
            ],
        }

    def stats(self) -> dict:
        by_st = dict(self.conn.execute("SELECT status, COUNT(*) FROM jitjat_memories GROUP BY status").fetchall())
        by_sc = dict(self.conn.execute("SELECT scope, COUNT(*) FROM jitjat_memories WHERE status='ACTIVE' GROUP BY scope").fetchall())
        tx_cnt = self.conn.execute("SELECT COUNT(*) FROM jitjat_tx_log").fetchone()[0]
        return {"db_path": self.db_path, "embedder_backend": self.embedder_backend, "sqlite_vec_loaded": self.has_sqlite_vec, "by_status": by_st, "active_by_scope": by_sc, "tx_log_entries": tx_cnt}
