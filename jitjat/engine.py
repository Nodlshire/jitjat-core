"""JITJAT Memory-Mapped N-ary Hypergraph Engine.

Provides sub-millisecond two-stage retrieval (AND-first FTS5 BM25 + CROSS JOIN
SQL CTE and global-visited in-RAM BFS), N-ary hypergraph node/edge/incidence
management, bi-temporal superseding, FadeMem adaptive decay, and deterministic
micro-unit plasticity support.
"""

from __future__ import annotations

import hashlib
import heapq
import json
import math
import re
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from .bootstrap import configure_connection, init_schema_on_connection, init_substrate_schema
from .qubo import format_capsule_line, pack_nodes_for_capsule

MICHELANGELO_MAX_TOKENS = 350
MICHELANGELO_MAX_CHARS = 1400
MIN_TRAVERSAL_WEIGHT = 0.15
VALID_TRACKS = frozenset({"VERBATIM", "MEMCELL", "MEMSCENE"})
_NON_WORD_RE = re.compile(r"[^\w\s-]")


def compute_fademem_weight(
    updated_at: float,
    access_count: int = 0,
    decay_half_life_days: Optional[float] = None,
    polarity: int = 1,
    node_type: str = "CONCEPT",
    now_ts: Optional[float] = None,
) -> float:
    """Compute FadeMem-style adaptive recency/frequency decay weight in (0.0, 1.0].

    Pinned inhibitory invariants (``polarity == -1`` or ``node_type == 'INHIBITS'``
    or ``decay_half_life_days is None``) never decay and always return ``1.0``.
    """
    if int(polarity) < 0 or node_type == "INHIBITS" or decay_half_life_days is None:
        return 1.0
    half_life = float(decay_half_life_days)
    if half_life <= 0.0:
        return 1.0
    now = time.time() if now_ts is None else float(now_ts)
    age_days = max(0.0, (now - float(updated_at)) / 86400.0)
    effective_half_life = half_life * (1.0 + 0.25 * math.log1p(max(0, int(access_count))))
    decay = math.exp(-math.log(2.0) * (age_days / effective_half_life))
    return round(max(0.05, min(1.0, decay)), 4)


def _extract_tokens(query_terms: str) -> List[str]:
    sanitized = _NON_WORD_RE.sub(" ", query_terms).strip()
    return [tok for tok in sanitized.split() if tok]


class JitJatEngineError(Exception):
    """Base exception for JITJAT hypergraph engine errors."""


class JitJatEngine:
    """Thread-safe SQLite WAL N-ary hypergraph substrate engine."""

    def __init__(self, db_path: str = "jitjat_cortex.db") -> None:
        self.db_path = db_path
        self._is_memory = db_path == ":memory:"
        self._local = threading.local()
        self._all_conns: List[sqlite3.Connection] = []
        self._lock = threading.Lock()
        self._tx_depth = 0

        # Write-invalidated & PRAGMA data_version-guarded in-RAM caches.
        self._cache_version: Optional[int] = None
        self._cache_dirty = True
        self._node_cache: Dict[str, Tuple[Any, ...]] = {}
        self._adj_cache: Dict[str, List[Tuple[str, str, str, int, float]]] = {}
        self._token_sets_cache: Dict[str, set[str]] = {}
        self._bow_vecs_cache: Dict[str, List[float]] = {}

        if self._is_memory:
            conn = self._ensure_connection()
            init_schema_on_connection(conn)
        else:
            init_substrate_schema(db_path)
            self._ensure_connection()

    def _ensure_connection(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30.0)
            configure_connection(conn)
            self._local.conn = conn
            with self._lock:
                self._all_conns.append(conn)
        return conn

    def _invalidate_caches(self, node_id: Optional[str] = None) -> None:
        self._cache_dirty = True
        if node_id is None:
            self._token_sets_cache.clear()
            self._bow_vecs_cache.clear()
        else:
            self._token_sets_cache.pop(node_id, None)
            self._bow_vecs_cache.pop(node_id, None)

    def _refresh_graph_cache_if_needed(self, conn: sqlite3.Connection) -> None:
        row = conn.execute("PRAGMA data_version;").fetchone()
        cur_ver = int(row[0]) if row else 0
        if not self._cache_dirty and self._cache_version == cur_ver:
            return

        if self._cache_version is not None and self._cache_version != cur_ver:
            # External writer mutated the DB; drop text-derived caches too.
            self._token_sets_cache.clear()
            self._bow_vecs_cache.clear()

        node_rows = conn.execute(
            """
            SELECT node_id, node_type, canonical_symbol, track, entity_key,
                   valid_from, valid_until, superseded_by, access_count,
                   decay_half_life_days, updated_at, spec_text, status
            FROM synaptic_hypergraph_nodes;
            """
        ).fetchall()
        node_map: Dict[str, Tuple[Any, ...]] = {}
        for r in node_rows:
            tup = (
                r[0], r[1], r[2], r[3], r[4],
                r[5], r[6], r[7], r[8], r[9],
                r[10], r[11], r[12],
            )
            node_map[str(r[0])] = tup

        adj_map: Dict[str, List[Tuple[str, str, str, int, float]]] = {}
        edge_rows = conn.execute(
            """
            SELECT src.node_id, tgt.node_id, e.edge_id, e.relation_type, e.polarity, e.weight_w
            FROM synaptic_incidence src
            JOIN synaptic_hypergraph_edges e ON e.edge_id = src.edge_id
            JOIN synaptic_incidence tgt ON tgt.edge_id = e.edge_id
            WHERE src.incident_role = 'SOURCE_CONJUNCT'
              AND tgt.incident_role IN ('TARGET_OUTCOME', 'INHIBITOR_GATE');
            """
        ).fetchall()
        for src_id, dst_id, edge_id, rel_type, pol, w in edge_rows:
            adj_map.setdefault(str(src_id), []).append(
                (str(dst_id), str(edge_id), str(rel_type), int(pol), float(w))
            )

        self._node_cache = node_map
        self._adj_cache = adj_map
        self._cache_version = cur_ver
        self._cache_dirty = False

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Batch multiple writes into a single SQLite commit."""
        conn = self._ensure_connection()
        self._tx_depth += 1
        try:
            yield conn
            if self._tx_depth == 1:
                conn.commit()
        except Exception:
            if self._tx_depth == 1:
                conn.rollback()
            raise
        finally:
            self._tx_depth -= 1

    def _maybe_commit(self, conn: sqlite3.Connection, commit: bool) -> None:
        if commit and self._tx_depth == 0:
            conn.commit()

    def upsert_node(
        self,
        node_id: str,
        canonical_symbol: str,
        spec_text: str,
        node_type: str = "FACULTY",
        source_path: Optional[str] = None,
        ast_locator: Optional[str] = None,
        spec_summary: Optional[str] = None,
        surface_aliases: str = "",
        base_jat_pct: float = 25.0,
        status: str = "ACTIVE",
        updated_at: Optional[int] = None,
        track: str = "VERBATIM",
        entity_key: Optional[str] = None,
        valid_from: Optional[float] = None,
        valid_until: Optional[float] = None,
        superseded_by: Optional[str] = None,
        decay_half_life_days: Optional[float] = None,
        supersede_existing: bool = True,
        commit: bool = True,
    ) -> str:
        """Insert or update a hypergraph node (FTS5 synced via rowid trigger)."""
        conn = self._ensure_connection()
        now = int(time.time()) if updated_at is None else int(updated_at)
        now_f = float(now)
        eff_track = (track or "VERBATIM").strip().upper()
        if eff_track not in VALID_TRACKS:
            raise JitJatEngineError(f"Unsupported track: {track}. Must be one of {sorted(VALID_TRACKS)}.")
        eff_valid_from = now_f if valid_from is None else float(valid_from)
        # Inhibit/pinned guardrails always keep infinite half-life (NULL).
        eff_half_life = None if node_type == "INHIBITS" else decay_half_life_days
        summary = spec_summary if spec_summary is not None else spec_text[:240]
        aliases = surface_aliases if surface_aliases else canonical_symbol
        sha = hashlib.sha256(spec_text.encode("utf-8")).hexdigest()

        if entity_key and supersede_existing and valid_until is None and status == "ACTIVE":
            conn.execute(
                """
                UPDATE synaptic_hypergraph_nodes
                SET valid_until = ?,
                    superseded_by = ?,
                    updated_at = ?
                WHERE entity_key = ?
                  AND node_id != ?
                  AND status = 'ACTIVE'
                  AND valid_until IS NULL
                  AND superseded_by IS NULL;
                """,
                (eff_valid_from, node_id, now, entity_key, node_id),
            )

        conn.execute(
            """
            INSERT INTO synaptic_hypergraph_nodes (
                node_id, node_type, canonical_symbol, source_path, ast_locator,
                spec_text, spec_summary, surface_aliases, content_sha256, base_jat_pct,
                ltp_micro_units, status, created_at, updated_at,
                track, entity_key, valid_from, valid_until, superseded_by,
                access_count, decay_half_life_days
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            ON CONFLICT(node_id) DO UPDATE SET
                node_type = excluded.node_type,
                canonical_symbol = excluded.canonical_symbol,
                source_path = excluded.source_path,
                ast_locator = excluded.ast_locator,
                spec_text = excluded.spec_text,
                spec_summary = excluded.spec_summary,
                surface_aliases = excluded.surface_aliases,
                content_sha256 = excluded.content_sha256,
                base_jat_pct = excluded.base_jat_pct,
                status = excluded.status,
                updated_at = excluded.updated_at,
                track = excluded.track,
                entity_key = excluded.entity_key,
                valid_from = excluded.valid_from,
                valid_until = excluded.valid_until,
                superseded_by = excluded.superseded_by,
                decay_half_life_days = excluded.decay_half_life_days;
            """,
            (
                node_id,
                node_type,
                canonical_symbol,
                source_path,
                ast_locator,
                spec_text,
                summary,
                aliases,
                sha,
                float(base_jat_pct),
                status,
                now,
                now,
                eff_track,
                entity_key,
                eff_valid_from,
                None if valid_until is None else float(valid_until),
                superseded_by,
                None if eff_half_life is None else float(eff_half_life),
            ),
        )
        self._invalidate_caches(node_id)
        self._maybe_commit(conn, commit)
        return node_id

    def supersede_node(
        self,
        old_node_id: str,
        new_node_id: str,
        canonical_symbol: str,
        spec_text: str,
        node_type: Optional[str] = None,
        entity_key: Optional[str] = None,
        track: Optional[str] = None,
        surface_aliases: str = "",
        decay_half_life_days: Optional[float] = None,
        effective_at: Optional[float] = None,
    ) -> Dict[str, str]:
        """Explicitly supersede ``old_node_id`` with a new bi-temporal node."""
        old = self.get_node(old_node_id)
        if old is None:
            raise JitJatEngineError(f"Cannot supersede missing node: {old_node_id}")
        ts = time.time() if effective_at is None else float(effective_at)
        eff_entity = entity_key if entity_key is not None else old.get("entity_key")
        eff_type = node_type if node_type is not None else str(old["node_type"])
        eff_track = track if track is not None else str(old.get("track") or "VERBATIM")
        eff_half_life = (
            decay_half_life_days
            if decay_half_life_days is not None
            else old.get("decay_half_life_days")
        )

        with self.transaction() as conn:
            self.upsert_node(
                node_id=new_node_id,
                canonical_symbol=canonical_symbol,
                spec_text=spec_text,
                node_type=eff_type,
                source_path=old.get("source_path"),
                surface_aliases=surface_aliases or canonical_symbol,
                updated_at=int(ts),
                track=eff_track,
                entity_key=eff_entity,
                valid_from=ts,
                valid_until=None,
                decay_half_life_days=eff_half_life,
                supersede_existing=bool(eff_entity),
                commit=False,
            )
            conn.execute(
                """
                UPDATE synaptic_hypergraph_nodes
                SET valid_until = ?,
                    superseded_by = ?,
                    updated_at = ?
                WHERE node_id = ?;
                """,
                (ts, new_node_id, int(ts), old_node_id),
            )
            self._invalidate_caches(old_node_id)
        return {"old_node_id": old_node_id, "new_node_id": new_node_id}

    def batch_insert_nodes(self, node_rows: List[Tuple[Any, ...]]) -> None:
        """Batch-upsert hypergraph nodes with zero duplicate FTS5 rows.

        Accepts either legacy 13-tuples or extended 21-tuples containing
        ``surface_aliases`` and v2.1.0 bi-temporal / FadeMem fields:
        ``(node_id, node_type, canonical_symbol, source_path, ast_locator,
           spec_text, spec_summary, content_sha256, base_jat_pct,
           ltp_micro_units, status, created_at, updated_at[,
           surface_aliases, track, entity_key, valid_from, valid_until,
           superseded_by, access_count, decay_half_life_days])``.
        """
        if not node_rows:
            return
        normalized: List[Tuple[Any, ...]] = []
        for r in node_rows:
            n_len = len(r)
            if n_len < 13:
                raise JitJatEngineError(f"Expected >= 13 columns in node row, got {n_len}.")
            node_id, node_type, canonical_symbol, source_path, ast_locator = r[0], r[1], r[2], r[3], r[4]
            spec_text, spec_summary, content_sha256, base_jat_pct = r[5], r[6], r[7], r[8]
            ltp_micro_units, status, created_at, updated_at = r[9], r[10], r[11], r[12]

            surface_aliases = r[13] if n_len > 13 and r[13] is not None else str(canonical_symbol)
            track = str(r[14] or "VERBATIM").strip().upper() if n_len > 14 else "VERBATIM"
            if track not in VALID_TRACKS:
                raise JitJatEngineError(f"Unsupported track: {track}")
            entity_key = r[15] if n_len > 15 else None
            valid_from = r[16] if n_len > 16 else float(created_at)
            valid_until = r[17] if n_len > 17 else None
            superseded_by = r[18] if n_len > 18 else None
            access_count = int(r[19]) if n_len > 19 and r[19] is not None else 0
            decay_half_life_days = (
                None if node_type == "INHIBITS" else (r[20] if n_len > 20 else None)
            )
            normalized.append(
                (
                    node_id, node_type, canonical_symbol, source_path, ast_locator,
                    spec_text, spec_summary, surface_aliases, content_sha256,
                    float(base_jat_pct), int(ltp_micro_units), status,
                    int(created_at), int(updated_at), track, entity_key,
                    None if valid_from is None else float(valid_from),
                    None if valid_until is None else float(valid_until),
                    superseded_by, access_count,
                    None if decay_half_life_days is None else float(decay_half_life_days),
                )
            )

        conn = self._ensure_connection()
        conn.executemany(
            """
            INSERT INTO synaptic_hypergraph_nodes (
                node_id, node_type, canonical_symbol, source_path, ast_locator,
                spec_text, spec_summary, surface_aliases, content_sha256, base_jat_pct,
                ltp_micro_units, status, created_at, updated_at,
                track, entity_key, valid_from, valid_until, superseded_by,
                access_count, decay_half_life_days
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(node_id) DO UPDATE SET
                node_type = excluded.node_type,
                canonical_symbol = excluded.canonical_symbol,
                source_path = excluded.source_path,
                ast_locator = excluded.ast_locator,
                spec_text = excluded.spec_text,
                spec_summary = excluded.spec_summary,
                surface_aliases = excluded.surface_aliases,
                content_sha256 = excluded.content_sha256,
                base_jat_pct = excluded.base_jat_pct,
                ltp_micro_units = excluded.ltp_micro_units,
                status = excluded.status,
                updated_at = excluded.updated_at,
                track = excluded.track,
                entity_key = excluded.entity_key,
                valid_from = excluded.valid_from,
                valid_until = excluded.valid_until,
                superseded_by = excluded.superseded_by,
                access_count = excluded.access_count,
                decay_half_life_days = excluded.decay_half_life_days;
            """,
            normalized,
        )
        self._invalidate_caches()
        self._maybe_commit(conn, True)

    def add_hyperedge(
        self,
        source_ids: List[str],
        target_ids: List[str],
        relation_type: str = "ASSOCIATIVE",
        edge_id: Optional[str] = None,
        weight_w: float = 0.5,
        polarity: int = 1,
        guard_predicate: Optional[Dict[str, Any]] = None,
        inhibitor_ids: Optional[List[str]] = None,
        verifier_ids: Optional[List[str]] = None,
        preserve_weight_on_conflict: bool = True,
        commit: bool = True,
    ) -> str:
        """Create or update an N-ary hyperedge and its incidence bindings.

        Note: ``guard_predicate`` and ``verifier_ids`` (``VERIFIER_GATE``) are
        persisted as reserved metadata for future clause evaluators and are not
        currently evaluated during traversal.
        """
        if not source_ids or not target_ids:
            raise JitJatEngineError("Hyperedge requires at least one source_id and one target_id.")

        conn = self._ensure_connection()
        now = int(time.time())
        eid = edge_id or f"EDGE-{uuid.uuid4().hex[:12]}"
        clamped_w = max(-1.0, min(1.0, float(weight_w)))
        pol = -1 if int(polarity) < 0 else 1
        guard_json = json.dumps(guard_predicate) if guard_predicate else "{}"

        if preserve_weight_on_conflict:
            conn.execute(
                """
                INSERT INTO synaptic_hypergraph_edges (
                    edge_id, relation_type, guard_predicate_json, polarity,
                    ltp_micro_units, success_count, logic_fail_count, weight_w,
                    jat_elastic_pct, last_activated_at, created_at
                ) VALUES (?, ?, ?, ?, 0, 0, 0, ?, 25.0, ?, ?)
                ON CONFLICT(edge_id) DO UPDATE SET
                    relation_type = excluded.relation_type,
                    guard_predicate_json = excluded.guard_predicate_json,
                    last_activated_at = excluded.last_activated_at;
                """,
                (eid, relation_type, guard_json, pol, clamped_w, now, now),
            )
        else:
            conn.execute(
                """
                INSERT INTO synaptic_hypergraph_edges (
                    edge_id, relation_type, guard_predicate_json, polarity,
                    ltp_micro_units, success_count, logic_fail_count, weight_w,
                    jat_elastic_pct, last_activated_at, created_at
                ) VALUES (?, ?, ?, ?, 0, 0, 0, ?, 25.0, ?, ?)
                ON CONFLICT(edge_id) DO UPDATE SET
                    relation_type = excluded.relation_type,
                    guard_predicate_json = excluded.guard_predicate_json,
                    polarity = excluded.polarity,
                    weight_w = excluded.weight_w,
                    last_activated_at = excluded.last_activated_at;
                """,
                (eid, relation_type, guard_json, pol, clamped_w, now, now),
            )

        incidence_rows: List[Tuple[str, str, str, int]] = []
        for idx, nid in enumerate(source_ids):
            incidence_rows.append((eid, nid, "SOURCE_CONJUNCT", idx))
        for idx, nid in enumerate(target_ids):
            incidence_rows.append((eid, nid, "TARGET_OUTCOME", idx))
        for idx, nid in enumerate(inhibitor_ids or []):
            incidence_rows.append((eid, nid, "INHIBITOR_GATE", idx))
        for idx, nid in enumerate(verifier_ids or []):
            incidence_rows.append((eid, nid, "VERIFIER_GATE", idx))

        conn.executemany(
            """
            INSERT OR IGNORE INTO synaptic_incidence (
                edge_id, node_id, incident_role, evaluation_order
            ) VALUES (?, ?, ?, ?);
            """,
            incidence_rows,
        )
        self._invalidate_caches()
        self._maybe_commit(conn, commit)
        return eid

    def get_node(self, node_id: str) -> Optional[Dict[str, Any]]:
        """Fetch a single node by node_id."""
        conn = self._ensure_connection()
        row = conn.execute(
            "SELECT * FROM synaptic_hypergraph_nodes WHERE node_id = ?;",
            (node_id,),
        ).fetchone()
        return dict(row) if row else None

    def get_node_by_symbol(self, canonical_symbol: str) -> Optional[Dict[str, Any]]:
        """Fetch a single node by its unique canonical_symbol."""
        conn = self._ensure_connection()
        row = conn.execute(
            "SELECT * FROM synaptic_hypergraph_nodes WHERE canonical_symbol = ?;",
            (canonical_symbol,),
        ).fetchone()
        return dict(row) if row else None

    def _query_fts_seeds(
        self,
        conn: sqlite3.Connection,
        tokens: List[str],
        limit: int = 6,
        include_superseded: bool = False,
        now_ts: Optional[float] = None,
    ) -> List[Tuple[str, float]]:
        """AND-first FTS5 BM25 seed lookup with integer rowid CROSS JOIN and OR fallback."""
        if not tokens:
            return []
        now = time.time() if now_ts is None else float(now_ts)
        tf = (
            ""
            if include_superseded
            else "AND n.superseded_by IS NULL AND (n.valid_until IS NULL OR n.valid_until > ?)"
        )
        sql = f"""
            SELECT n.node_id, bm25(synaptic_lexicon_fts, 0.0, 10.0, 5.0, 1.0) AS rank_score
            FROM synaptic_lexicon_fts f
            CROSS JOIN synaptic_hypergraph_nodes n ON n.rowid = f.rowid
            WHERE synaptic_lexicon_fts MATCH ?
              AND n.status = 'ACTIVE'
              {tf}
            ORDER BY rank_score ASC
            LIMIT ?;
        """
        expressions = [" AND ".join(f'"{tok}"' for tok in tokens)]
        if len(tokens) > 1:
            expressions.append(" OR ".join(f'"{tok}"' for tok in tokens))

        for expr in expressions:
            params: Tuple[Any, ...] = (
                (expr, int(limit)) if include_superseded else (expr, now, int(limit))
            )
            try:
                rows = conn.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                return []
            if rows:
                return [(str(r[0]), float(r[1])) for r in rows]
        return []

    def search_lexicon(self, query_terms: str, limit: int = 5) -> List[Dict[str, Any]]:
        """Stage 1 FTS5 BM25 lexical search (AND-first with OR fallback)."""
        tokens = _extract_tokens(query_terms)
        if not tokens:
            return []
        conn = self._ensure_connection()
        seeds = self._query_fts_seeds(conn, tokens, limit=limit)
        if not seeds:
            return []
        node_ids = [s[0] for s in seeds]
        ph = ",".join("?" for _ in node_ids)
        row_map = {
            str(r["node_id"]): r
            for r in conn.execute(
                f"SELECT node_id, node_type, canonical_symbol, spec_summary "
                f"FROM synaptic_hypergraph_nodes WHERE node_id IN ({ph});",
                node_ids,
            ).fetchall()
        }
        out: List[Dict[str, Any]] = []
        for nid, score in seeds:
            r = row_map.get(nid)
            if r is not None:
                out.append(
                    {
                        "node_id": r["node_id"],
                        "node_type": r["node_type"],
                        "canonical_symbol": r["canonical_symbol"],
                        "spec_summary": r["spec_summary"],
                        "rank_score": score,
                    }
                )
        return out

    def traverse_hypergraph_sql(
        self,
        seed_node_id: Optional[str] = None,
        query_terms: Optional[str] = None,
        max_hops: int = 3,
        min_weight: float = MIN_TRAVERSAL_WEIGHT,
        limit: int = 8,
        include_superseded: bool = False,
        now_ts: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """Direct SQLite recursive CTE traversal using CROSS JOIN, INSTR, and corrected bm25."""
        conn = self._ensure_connection()
        now = time.time() if now_ts is None else float(now_ts)
        tf = (
            ""
            if include_superseded
            else "AND n.superseded_by IS NULL AND (n.valid_until IS NULL OR n.valid_until > :now_ts)"
        )
        walk_tf = (
            ""
            if include_superseded
            else "AND tgt_n.superseded_by IS NULL AND (tgt_n.valid_until IS NULL OR tgt_n.valid_until > :now_ts)"
        )

        seed_rows: List[Tuple[str, Optional[float]]]
        if seed_node_id:
            seed_rows = [(seed_node_id, None)]
        else:
            if not query_terms:
                return []
            tokens = _extract_tokens(query_terms)
            if not tokens:
                return []
            fts_seeds = self._query_fts_seeds(
                conn,
                tokens,
                limit=6,
                include_superseded=include_superseded,
                now_ts=now,
            )
            if not fts_seeds:
                return []
            seed_rows = [(nid, score) for nid, score in fts_seeds]

        bm25_map = {nid: score for nid, score in seed_rows if score is not None}
        ph_params = {f"s{i}": nid for i, (nid, _) in enumerate(seed_rows)}
        ph_sql = ", ".join(f":s{i}" for i in range(len(seed_rows)))

        sql = f"""
        WITH RECURSIVE hypergraph_walk(
            node_id, relation_type, polarity, effective_weight, depth, path_trace
        ) AS (
            SELECT
                n.node_id,
                'SEED' AS relation_type,
                CASE WHEN n.node_type = 'INHIBITS' THEN -1 ELSE 1 END AS polarity,
                1.0 AS effective_weight,
                0 AS depth,
                n.node_id AS path_trace
            FROM synaptic_hypergraph_nodes n
            WHERE n.node_id IN ({ph_sql})
              AND n.status = 'ACTIVE'
              {tf}

            UNION ALL

            SELECT
                target_inc.node_id,
                e.relation_type,
                CASE WHEN tgt_n.node_type = 'INHIBITS' THEN -1 ELSE e.polarity END,
                w.effective_weight * ABS(e.weight_w),
                w.depth + 1,
                w.path_trace || ',' || target_inc.node_id
            FROM hypergraph_walk w
            JOIN synaptic_incidence src_inc
                ON src_inc.node_id = w.node_id AND src_inc.incident_role = 'SOURCE_CONJUNCT'
            JOIN synaptic_hypergraph_edges e
                ON e.edge_id = src_inc.edge_id
            JOIN synaptic_incidence target_inc
                ON target_inc.edge_id = e.edge_id
                AND target_inc.incident_role IN ('TARGET_OUTCOME', 'INHIBITOR_GATE')
            CROSS JOIN synaptic_hypergraph_nodes tgt_n
                ON tgt_n.node_id = target_inc.node_id
            WHERE w.depth < :max_hops
              AND tgt_n.status = 'ACTIVE'
              {walk_tf}
              AND (e.weight_w >= :min_weight OR e.polarity = -1 OR tgt_n.node_type = 'INHIBITS')
              AND INSTR(',' || w.path_trace || ',', ',' || target_inc.node_id || ',') = 0
        ),
        ranked AS (
            SELECT
                node_id,
                relation_type,
                polarity,
                effective_weight,
                depth,
                ROW_NUMBER() OVER (
                    PARTITION BY node_id
                    ORDER BY polarity ASC, effective_weight DESC, depth ASC
                ) AS rn
            FROM hypergraph_walk
        )
        SELECT
            n.node_id,
            n.node_type,
            n.canonical_symbol,
            n.track,
            n.entity_key,
            n.valid_from,
            n.valid_until,
            n.superseded_by,
            n.access_count,
            n.decay_half_life_days,
            n.updated_at,
            r.relation_type,
            r.polarity,
            r.effective_weight AS priority_weight,
            r.depth,
            n.spec_text
        FROM ranked r
        CROSS JOIN synaptic_hypergraph_nodes n ON n.node_id = r.node_id
        WHERE r.rn = 1;
        """
        params: Dict[str, Any] = {
            **ph_params,
            "max_hops": int(max_hops),
            "min_weight": float(min_weight),
            "now_ts": now,
        }
        rows = conn.execute(sql, params).fetchall()
        items = self._score_and_sort_items(rows, bm25_map, now, limit)
        return items

    def _score_and_sort_items(
        self,
        raw_rows: List[Tuple[Any, ...]],
        bm25_map: Dict[str, Optional[float]],
        now: float,
        limit: int,
    ) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for r in raw_rows:
            node_id = str(r[0])
            node_type = str(r[1])
            pol = -1 if node_type == "INHIBITS" or int(r[12]) < 0 else 1
            pw = float(r[13])
            decay_w = compute_fademem_weight(
                updated_at=float(r[10] or now),
                access_count=int(r[8] or 0),
                decay_half_life_days=r[9],
                polarity=pol,
                node_type=node_type,
                now_ts=now,
            )
            eff = round(pw * decay_w, 4)
            items.append(
                {
                    "node_id": node_id,
                    "node_type": node_type,
                    "canonical_symbol": str(r[2]),
                    "track": str(r[3] or "VERBATIM"),
                    "entity_key": r[4],
                    "valid_from": r[5],
                    "valid_until": r[6],
                    "superseded_by": r[7],
                    "access_count": int(r[8] or 0),
                    "decay_half_life_days": r[9],
                    "updated_at": r[10],
                    "relation_type": str(r[11]),
                    "polarity": pol,
                    "priority_weight": round(pw, 4),
                    "depth": int(r[14]),
                    "bm25_score": bm25_map.get(node_id),
                    "spec_text": str(r[15]),
                    "fademem_weight": decay_w,
                    "effective_score": eff,
                }
            )
        items.sort(
            key=lambda x: (
                0 if int(x["polarity"]) < 0 or x["node_type"] == "INHIBITS" else 1,
                -float(x["effective_score"]),
                int(x["depth"]),
                str(x["node_id"]),
            )
        )
        return items[: int(limit)]

    def traverse_hypergraph(
        self,
        seed_node_id: Optional[str] = None,
        query_terms: Optional[str] = None,
        max_hops: int = 3,
        min_weight: float = MIN_TRAVERSAL_WEIGHT,
        limit: int = 8,
        include_superseded: bool = False,
        now_ts: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """Execute fast global-visited BFS over the data_version-guarded adjacency cache."""
        conn = self._ensure_connection()
        now = time.time() if now_ts is None else float(now_ts)
        self._refresh_graph_cache_if_needed(conn)
        nodes = self._node_cache
        adj = self._adj_cache

        seed_pairs: List[Tuple[str, Optional[float]]]
        if seed_node_id:
            if seed_node_id not in nodes:
                return []
            seed_pairs = [(seed_node_id, None)]
        else:
            if not query_terms:
                return []
            tokens = _extract_tokens(query_terms)
            if not tokens:
                return []
            fts_seeds = self._query_fts_seeds(
                conn,
                tokens,
                limit=6,
                include_superseded=include_superseded,
                now_ts=now,
            )
            if not fts_seeds:
                return []
            seed_pairs = [(nid, sc) for nid, sc in fts_seeds]

        def _is_live(tup: Tuple[Any, ...]) -> bool:
            # tup indices: 6=valid_until, 7=superseded_by, 12=status
            if tup[12] != "ACTIVE":
                return False
            if include_superseded:
                return True
            if tup[7] is not None:
                return False
            vu = tup[6]
            return vu is None or float(vu) > now

        # Global best state per visited node prevents exponential diamond-DAG blowup.
        # Priority key: (-abs_weight, depth, node_id) with max-weight heap via negation.
        best: Dict[str, Tuple[int, float, int, str]] = {}
        bm25_map: Dict[str, Optional[float]] = {}
        heap: List[Tuple[float, int, str]] = []

        for nid, sc in seed_pairs:
            ntup = nodes.get(nid)
            if ntup is None or not _is_live(ntup):
                continue
            pol = -1 if ntup[1] == "INHIBITS" else 1
            best[nid] = (pol, 1.0, 0, "SEED")
            bm25_map[nid] = sc
            heapq.heappush(heap, (-1.0, 0, nid))

        max_h = int(max_hops)
        min_w = float(min_weight)
        while heap:
            neg_w, depth, nid = heapq.heappop(heap)
            ew = -neg_w
            cur = best.get(nid)
            if cur is None or ew < cur[1] - 1e-12:
                continue
            if depth >= max_h:
                continue
            for dst_id, _edge_id, rel_type, e_pol, e_w in adj.get(nid, ()):
                dst_tup = nodes.get(dst_id)
                if dst_tup is None or not _is_live(dst_tup):
                    continue
                is_inh = dst_tup[1] == "INHIBITS" or e_pol < 0
                if e_w < min_w and not is_inh:
                    continue
                nw = ew * abs(e_w)
                pol = -1 if is_inh else 1
                nd = depth + 1
                prev = best.get(dst_id)
                if prev is None:
                    best[dst_id] = (pol, nw, nd, rel_type)
                    heapq.heappush(heap, (-nw, nd, dst_id))
                else:
                    p_pol, p_w, p_d, _ = prev
                    better = (
                        (pol < p_pol)
                        or (pol == p_pol and nw > p_w + 1e-12)
                        or (pol == p_pol and abs(nw - p_w) <= 1e-12 and nd < p_d)
                    )
                    if better:
                        best[dst_id] = (pol, nw, nd, rel_type)
                        heapq.heappush(heap, (-nw, nd, dst_id))

        raw_rows: List[Tuple[Any, ...]] = []
        for nid, (pol, pw, depth, rel_type) in best.items():
            t = nodes[nid]
            raw_rows.append(
                (
                    t[0], t[1], t[2], t[3], t[4], t[5], t[6], t[7],
                    t[8], t[9], t[10], rel_type, pol, pw, depth, t[11],
                )
            )
        return self._score_and_sort_items(raw_rows, bm25_map, now, limit)

    def _find_excluded_temporal_nodes(
        self, query_terms: str, now_ts: Optional[float] = None, limit: int = 10
    ) -> List[Dict[str, Any]]:
        """Identify FTS5-matching nodes excluded because they are superseded or expired."""
        tokens = _extract_tokens(query_terms)
        if not tokens:
            return []
        fts_expr = " OR ".join(f'"{tok}"' for tok in tokens)
        now = time.time() if now_ts is None else float(now_ts)
        conn = self._ensure_connection()
        try:
            rows = conn.execute(
                """
                SELECT n.node_id, n.canonical_symbol, n.valid_until, n.superseded_by, n.status
                FROM synaptic_lexicon_fts f
                CROSS JOIN synaptic_hypergraph_nodes n ON n.rowid = f.rowid
                WHERE synaptic_lexicon_fts MATCH ?
                  AND (n.superseded_by IS NOT NULL OR (n.valid_until IS NOT NULL AND n.valid_until <= ?))
                LIMIT ?;
                """,
                (fts_expr, now, int(limit)),
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        return [dict(r) for r in rows]

    def query_capsule(
        self,
        query_terms: str,
        max_hops: int = 3,
        max_tokens: int = MICHELANGELO_MAX_TOKENS,
        use_qubo: bool = False,
        tau_lead: float = 0.65,
        record_access: bool = False,
    ) -> Dict[str, Any]:
        """Run two-stage FTS5 + global-visited BFS retrieval clamped to <= 350 tokens."""
        t0 = time.perf_counter()
        # Give QUBO a wider candidate pool so duplicate suppression & type-aware packing work.
        candidate_limit = 32 if use_qubo else 16
        nodes = self.traverse_hypergraph(
            query_terms=query_terms,
            max_hops=max_hops,
            limit=candidate_limit,
        )
        packed_nodes, packer_used = pack_nodes_for_capsule(
            nodes=nodes,
            max_tokens=max_tokens,
            use_qubo=use_qubo,
            tau_lead=tau_lead,
            token_sets_cache=self._token_sets_cache,
            bow_vecs_cache=self._bow_vecs_cache,
        )

        max_chars = min(MICHELANGELO_MAX_CHARS, max_tokens * 4)
        capsule_lines: List[str] = []
        total_chars = 0
        total_tokens = 0
        selected_ids: List[str] = []

        for item in packed_nodes:
            line = format_capsule_line(item)
            est_tokens = max(1, (len(line) + 3) // 4)
            sep = 1 if capsule_lines else 0
            if total_tokens + est_tokens > max_tokens or total_chars + sep + len(line) > max_chars:
                remaining_chars = max_chars - total_chars - sep - 3
                if remaining_chars > 20:
                    clipped = line[:remaining_chars].rstrip() + "..."
                    capsule_lines.append(clipped)
                    selected_ids.append(str(item["node_id"]))
                    total_chars += sep + len(clipped)
                    total_tokens += max(1, (len(clipped) + 3) // 4)
                break

            capsule_lines.append(line)
            selected_ids.append(str(item["node_id"]))
            total_chars += sep + len(line)
            total_tokens += est_tokens

        capsule_text = "\n".join(capsule_lines)
        latency_ms = (time.perf_counter() - t0) * 1000.0

        if record_access and selected_ids:
            conn = self._ensure_connection()
            placeholders = ",".join("?" for _ in selected_ids)
            conn.execute(
                f"UPDATE synaptic_hypergraph_nodes SET access_count = access_count + 1 "
                f"WHERE node_id IN ({placeholders});",
                selected_ids,
            )
            conn.commit()
            self._invalidate_caches()

        return {
            "query": query_terms,
            "latency_ms": round(latency_ms, 4),
            "packer": packer_used,
            "node_count": len(capsule_lines),
            "estimated_tokens": min(max_tokens, (len(capsule_text) + 3) // 4) if capsule_text else 0,
            "char_count": len(capsule_text),
            "capsule_text": capsule_text,
            "nodes": packed_nodes,
        }

    def trace_query(
        self,
        query_terms: str,
        max_hops: int = 3,
        max_tokens: int = MICHELANGELO_MAX_TOKENS,
        use_qubo: bool = False,
        tau_lead: float = 0.65,
    ) -> Dict[str, Any]:
        """Return detailed observability telemetry for a single retrieval query."""
        now = time.time()
        cap = self.query_capsule(
            query_terms=query_terms,
            max_hops=max_hops,
            max_tokens=max_tokens,
            use_qubo=use_qubo,
            tau_lead=tau_lead,
        )
        excluded = self._find_excluded_temporal_nodes(query_terms=query_terms, now_ts=now)
        candidates = [
            {
                "node_id": n["node_id"],
                "canonical_symbol": n["canonical_symbol"],
                "node_type": n["node_type"],
                "track": n.get("track", "VERBATIM"),
                "polarity": n["polarity"],
                "bm25_score": n.get("bm25_score"),
                "priority_weight": n["priority_weight"],
                "fademem_weight": n.get("fademem_weight", 1.0),
                "effective_score": n.get("effective_score", n["priority_weight"]),
                "depth": n["depth"],
            }
            for n in cap["nodes"]
        ]
        return {
            "query": query_terms,
            "latency_ms": cap["latency_ms"],
            "packer": cap["packer"],
            "estimated_tokens": cap["estimated_tokens"],
            "node_count": cap["node_count"],
            "candidates": candidates,
            "excluded_temporal": excluded,
            "capsule_text": cap["capsule_text"],
        }

    def export_snapshot(self, output_path: str | Path) -> int:
        """Export current hypergraph nodes to a deterministic JSONL snapshot file."""
        conn = self._ensure_connection()
        rows = conn.execute(
            """
            SELECT node_id, node_type, canonical_symbol, track, entity_key,
                   content_sha256, status, valid_from, valid_until,
                   superseded_by, access_count, decay_half_life_days, updated_at
            FROM synaptic_hypergraph_nodes
            ORDER BY node_id ASC;
            """
        ).fetchall()
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(dict(r), sort_keys=True) + "\n")
        return len(rows)

    @staticmethod
    def diff_snapshots(path_a: str | Path, path_b: str | Path) -> Dict[str, Any]:
        """Compute deterministic added, removed, modified, and superseded node diffs."""

        def _load(p: str | Path) -> Dict[str, Dict[str, Any]]:
            records: Dict[str, Dict[str, Any]] = {}
            with Path(p).open("r", encoding="utf-8") as fh:
                for line in fh:
                    stripped = line.strip()
                    if not stripped:
                        continue
                    obj = json.loads(stripped)
                    records[str(obj["node_id"])] = obj
            return records

        a = _load(path_a)
        b = _load(path_b)
        keys_a = set(a.keys())
        keys_b = set(b.keys())

        added = sorted(keys_b - keys_a)
        removed = sorted(keys_a - keys_b)
        superseded: List[Dict[str, Any]] = []
        modified: List[Dict[str, Any]] = []

        for nid in sorted(keys_a & keys_b):
            ra, rb = a[nid], b[nid]
            if ra.get("superseded_by") != rb.get("superseded_by") and rb.get("superseded_by"):
                superseded.append(
                    {
                        "node_id": nid,
                        "old_superseded_by": ra.get("superseded_by"),
                        "new_superseded_by": rb.get("superseded_by"),
                        "valid_until": rb.get("valid_until"),
                    }
                )
            elif ra.get("content_sha256") != rb.get("content_sha256") or ra.get("status") != rb.get("status"):
                modified.append(
                    {
                        "node_id": nid,
                        "sha_before": ra.get("content_sha256"),
                        "sha_after": rb.get("content_sha256"),
                        "status_before": ra.get("status"),
                        "status_after": rb.get("status"),
                    }
                )

        return {
            "snapshot_a": str(path_a),
            "snapshot_b": str(path_b),
            "added": added,
            "removed": removed,
            "superseded": superseded,
            "modified": modified,
        }

    def get_stats(self) -> Dict[str, int]:
        """Return counts of active nodes, hyperedges, and incidence bindings."""
        conn = self._ensure_connection()
        nodes = conn.execute(
            "SELECT COUNT(*) FROM synaptic_hypergraph_nodes WHERE status = 'ACTIVE';"
        ).fetchone()[0]
        edges = conn.execute("SELECT COUNT(*) FROM synaptic_hypergraph_edges;").fetchone()[0]
        incidences = conn.execute("SELECT COUNT(*) FROM synaptic_incidence;").fetchone()[0]
        inhibits = conn.execute(
            "SELECT COUNT(*) FROM synaptic_hypergraph_nodes WHERE node_type = 'INHIBITS' AND status = 'ACTIVE';"
        ).fetchone()[0]
        return {
            "nodes": int(nodes),
            "edges": int(edges),
            "incidences": int(incidences),
            "inhibits": int(inhibits),
        }

    def close(self) -> None:
        """Close all thread-local SQLite connections."""
        with self._lock:
            for conn in self._all_conns:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            self._all_conns.clear()
        self._local.conn = None
