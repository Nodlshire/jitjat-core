"""JITJAT Memory-Mapped N-ary Hypergraph Engine.

Provides sub-2.5ms two-stage retrieval (FTS5 BM25 + cycle-safe recursive CTE),
N-ary hypergraph node/edge/incidence management, and deterministic micro-unit
plasticity updates with zero external dependencies.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .bootstrap import configure_connection, init_substrate_schema
from .qubo import pack_nodes_for_capsule

MICHELANGELO_MAX_TOKENS = 350
MICHELANGELO_MAX_CHARS = 1400
MIN_TRAVERSAL_WEIGHT = 0.15
VALID_TRACKS = frozenset({"VERBATIM", "MEMCELL", "MEMSCENE"})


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
    # Access frequency gently extends effective half-life (log-scaled spacing effect).
    effective_half_life = half_life * (1.0 + 0.25 * math.log1p(max(0, int(access_count))))
    decay = math.exp(-math.log(2.0) * (age_days / effective_half_life))
    return round(max(0.05, min(1.0, decay)), 4)


class JitJatEngineError(Exception):
    """Base exception for JITJAT hypergraph engine errors."""


class JitJatEngine:
    """Thread-safe SQLite WAL N-ary hypergraph substrate engine."""

    def __init__(self, db_path: str = "jitjat_cortex.db") -> None:
        self.db_path = db_path
        init_substrate_schema(db_path)
        self._local = threading.local()
        self._all_conns: List[sqlite3.Connection] = []
        self._lock = threading.Lock()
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
    ) -> str:
        """Insert or update a hypergraph node and refresh its FTS5 lexicon entry.

        If ``entity_key`` is supplied and ``supersede_existing=True``, any other
        currently active node sharing the same ``entity_key`` is automatically
        closed with ``valid_until`` and ``superseded_by`` pointing to this node.
        """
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
                spec_text, spec_summary, content_sha256, base_jat_pct,
                ltp_micro_units, status, created_at, updated_at,
                track, entity_key, valid_from, valid_until, superseded_by,
                access_count, decay_half_life_days
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            ON CONFLICT(node_id) DO UPDATE SET
                node_type = excluded.node_type,
                canonical_symbol = excluded.canonical_symbol,
                source_path = excluded.source_path,
                ast_locator = excluded.ast_locator,
                spec_text = excluded.spec_text,
                spec_summary = excluded.spec_summary,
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
        conn.execute("DELETE FROM synaptic_lexicon_fts WHERE node_id = ?;", (node_id,))
        conn.execute(
            """
            INSERT INTO synaptic_lexicon_fts (
                node_id, canonical_symbol, surface_aliases, spec_summary
            ) VALUES (?, ?, ?, ?);
            """,
            (node_id, canonical_symbol, surface_aliases or canonical_symbol, summary),
        )
        conn.commit()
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
        )

        conn = self._ensure_connection()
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
        conn.commit()
        return {"old_node_id": old_node_id, "new_node_id": new_node_id}

    def batch_insert_nodes(self, node_rows: List[Tuple[Any, ...]]) -> None:
        """Batch-insert hypergraph nodes and FTS5 entries in a single transaction."""
        conn = self._ensure_connection()
        conn.executemany(
            """
            INSERT OR REPLACE INTO synaptic_hypergraph_nodes (
                node_id, node_type, canonical_symbol, source_path, ast_locator,
                spec_text, spec_summary, content_sha256, base_jat_pct,
                ltp_micro_units, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            node_rows,
        )
        fts_rows = [(r[0], r[2], r[2], r[6]) for r in node_rows]
        conn.executemany(
            """
            INSERT INTO synaptic_lexicon_fts (
                node_id, canonical_symbol, surface_aliases, spec_summary
            ) VALUES (?, ?, ?, ?);
            """,
            fts_rows,
        )
        conn.commit()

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
    ) -> str:
        """Create or update an N-ary hyperedge and its incidence bindings."""
        if not source_ids or not target_ids:
            raise JitJatEngineError("Hyperedge requires at least one source_id and one target_id.")

        conn = self._ensure_connection()
        now = int(time.time())
        eid = edge_id or f"EDGE-{uuid.uuid4().hex[:12]}"
        clamped_w = max(-1.0, min(1.0, float(weight_w)))
        pol = -1 if int(polarity) < 0 else 1
        guard_json = json.dumps(guard_predicate or {})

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
        conn.commit()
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

    def search_lexicon(self, query_terms: str, limit: int = 5) -> List[Dict[str, Any]]:
        """Stage 1 FTS5 BM25 lexical search over indexed nodes."""
        sanitized = re.sub(r"[^\w\s-]", " ", query_terms).strip()
        tokens = [tok for tok in sanitized.split() if tok]
        if not tokens:
            return []

        fts_expr = " OR ".join(f'"{tok}"' for tok in tokens)
        conn = self._ensure_connection()
        try:
            rows = conn.execute(
                """
                SELECT
                    n.node_id,
                    n.node_type,
                    n.canonical_symbol,
                    n.spec_summary,
                    bm25(synaptic_lexicon_fts, 10.0, 5.0, 1.0) AS rank_score
                FROM synaptic_lexicon_fts f
                JOIN synaptic_hypergraph_nodes n ON n.node_id = f.node_id
                WHERE synaptic_lexicon_fts MATCH ?
                  AND n.status = 'ACTIVE'
                ORDER BY rank_score ASC
                LIMIT ?;
                """,
                (fts_expr, int(limit)),
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        return [dict(r) for r in rows]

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
        """Execute cycle-safe recursive CTE traversal with bi-temporal & FadeMem scoring."""
        conn = self._ensure_connection()
        now = time.time() if now_ts is None else float(now_ts)
        temporal_filter = (
            ""
            if include_superseded
            else "AND n.superseded_by IS NULL AND (n.valid_until IS NULL OR n.valid_until > :now_ts)"
        )
        if seed_node_id:
            sql = f"""
            WITH RECURSIVE hypergraph_walk(
                node_id, edge_id, relation_type, polarity, effective_weight, depth, path_trace
            ) AS (
                SELECT
                    n.node_id,
                    NULL AS edge_id,
                    'SEED' AS relation_type,
                    1 AS polarity,
                    1.0 AS effective_weight,
                    0 AS depth,
                    n.node_id AS path_trace
                FROM synaptic_hypergraph_nodes n
                WHERE n.node_id = :seed_node_id AND n.status = 'ACTIVE'
                  {temporal_filter}

                UNION ALL

                SELECT
                    target_inc.node_id,
                    e.edge_id,
                    e.relation_type,
                    e.polarity,
                    ROUND(w.effective_weight * ABS(e.weight_w), 4) AS effective_weight,
                    w.depth + 1 AS depth,
                    w.path_trace || ',' || target_inc.node_id AS path_trace
                FROM hypergraph_walk w
                JOIN synaptic_incidence src_inc
                    ON src_inc.node_id = w.node_id AND src_inc.incident_role = 'SOURCE_CONJUNCT'
                JOIN synaptic_hypergraph_edges e
                    ON e.edge_id = src_inc.edge_id
                JOIN synaptic_incidence target_inc
                    ON target_inc.edge_id = e.edge_id
                    AND target_inc.incident_role IN ('TARGET_OUTCOME', 'INHIBITOR_GATE')
                WHERE w.depth < :max_hops
                  AND (e.weight_w >= :min_weight OR e.polarity = -1)
                  AND (',' || w.path_trace || ',') NOT LIKE ('%,' || target_inc.node_id || ',%')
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
                w.relation_type,
                MIN(w.polarity) AS polarity,
                MAX(w.effective_weight) AS priority_weight,
                MIN(w.depth) AS depth,
                n.spec_text
            FROM hypergraph_walk w
            JOIN synaptic_hypergraph_nodes n ON n.node_id = w.node_id
            WHERE n.status = 'ACTIVE'
              {temporal_filter}
            GROUP BY n.node_id
            ORDER BY polarity ASC, priority_weight DESC, depth ASC
            LIMIT :limit;
            """
            rows = conn.execute(
                sql,
                {
                    "seed_node_id": seed_node_id,
                    "max_hops": int(max_hops),
                    "min_weight": float(min_weight),
                    "limit": int(limit),
                    "now_ts": now,
                },
            ).fetchall()
            items = [dict(r) for r in rows]
        else:
            if not query_terms:
                return []

            sanitized = re.sub(r"[^\w\s-]", " ", query_terms).strip()
            tokens = [tok for tok in sanitized.split() if tok]
            if not tokens:
                return []
            fts_expr = " OR ".join(f'"{tok}"' for tok in tokens)

            sql = f"""
            WITH RECURSIVE
            seed_anchors AS (
                SELECT
                    f.node_id,
                    bm25(synaptic_lexicon_fts, 10.0, 5.0, 1.0) AS rank_score
                FROM synaptic_lexicon_fts f
                JOIN synaptic_hypergraph_nodes n ON n.node_id = f.node_id
                WHERE synaptic_lexicon_fts MATCH :query_terms
                  AND n.status = 'ACTIVE'
                  {temporal_filter}
                ORDER BY rank_score ASC
                LIMIT 6
            ),
            hypergraph_walk(
                node_id, edge_id, relation_type, polarity, effective_weight, depth, path_trace, bm25_score
            ) AS (
                SELECT
                    n.node_id,
                    NULL AS edge_id,
                    'SEED' AS relation_type,
                    CASE WHEN n.node_type = 'INHIBITS' THEN -1 ELSE 1 END AS polarity,
                    1.0 AS effective_weight,
                    0 AS depth,
                    n.node_id AS path_trace,
                    s.rank_score AS bm25_score
                FROM synaptic_hypergraph_nodes n
                JOIN seed_anchors s ON n.node_id = s.node_id
                WHERE n.status = 'ACTIVE'
                  {temporal_filter}

                UNION ALL

                SELECT
                    target_inc.node_id,
                    e.edge_id,
                    e.relation_type,
                    e.polarity,
                    ROUND(w.effective_weight * ABS(e.weight_w), 4) AS effective_weight,
                    w.depth + 1 AS depth,
                    w.path_trace || ',' || target_inc.node_id AS path_trace,
                    w.bm25_score AS bm25_score
                FROM hypergraph_walk w
                JOIN synaptic_incidence src_inc
                    ON src_inc.node_id = w.node_id AND src_inc.incident_role = 'SOURCE_CONJUNCT'
                JOIN synaptic_hypergraph_edges e
                    ON e.edge_id = src_inc.edge_id
                JOIN synaptic_incidence target_inc
                    ON target_inc.edge_id = e.edge_id
                    AND target_inc.incident_role IN ('TARGET_OUTCOME', 'INHIBITOR_GATE')
                WHERE w.depth < :max_hops
                  AND (e.weight_w >= :min_weight OR e.polarity = -1)
                  AND (',' || w.path_trace || ',') NOT LIKE ('%,' || target_inc.node_id || ',%')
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
                w.relation_type,
                MIN(w.polarity) AS polarity,
                MAX(w.effective_weight) AS priority_weight,
                MIN(w.depth) AS depth,
                MIN(w.bm25_score) AS bm25_score,
                n.spec_text
            FROM hypergraph_walk w
            JOIN synaptic_hypergraph_nodes n ON n.node_id = w.node_id
            WHERE n.status = 'ACTIVE'
              {temporal_filter}
            GROUP BY n.node_id
            ORDER BY polarity ASC, priority_weight DESC, depth ASC
            LIMIT :limit;
            """
            try:
                rows = conn.execute(
                    sql,
                    {
                        "query_terms": fts_expr,
                        "max_hops": int(max_hops),
                        "min_weight": float(min_weight),
                        "limit": int(limit),
                        "now_ts": now,
                    },
                ).fetchall()
            except sqlite3.OperationalError:
                return []
            items = [dict(r) for r in rows]

        for item in items:
            if item.get("node_type") == "INHIBITS":
                item["polarity"] = -1
            decay_w = compute_fademem_weight(
                updated_at=float(item.get("updated_at") or now),
                access_count=int(item.get("access_count") or 0),
                decay_half_life_days=item.get("decay_half_life_days"),
                polarity=int(item.get("polarity", 1)),
                node_type=str(item.get("node_type", "CONCEPT")),
                now_ts=now,
            )
            item["fademem_weight"] = decay_w
            item["effective_score"] = round(float(item.get("priority_weight", 0.0)) * decay_w, 4)

        items.sort(
            key=lambda x: (
                0 if int(x.get("polarity", 1)) < 0 or x.get("node_type") == "INHIBITS" else 1,
                -float(x.get("effective_score", 0.0)),
                int(x.get("depth", 0)),
            )
        )
        return items

    def _find_excluded_temporal_nodes(
        self, query_terms: str, now_ts: Optional[float] = None, limit: int = 10
    ) -> List[Dict[str, Any]]:
        """Identify FTS5-matching nodes excluded because they are superseded or expired."""
        sanitized = re.sub(r"[^\w\s-]", " ", query_terms).strip()
        tokens = [tok for tok in sanitized.split() if tok]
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
                JOIN synaptic_hypergraph_nodes n ON n.node_id = f.node_id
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
        """Run two-stage FTS5 + recursive CTE retrieval clamped to <= 350 tokens."""
        t0 = time.perf_counter()
        nodes = self.traverse_hypergraph(query_terms=query_terms, max_hops=max_hops)
        packed_nodes, packer_used = pack_nodes_for_capsule(
            nodes=nodes,
            max_tokens=max_tokens,
            use_qubo=use_qubo,
            tau_lead=tau_lead,
        )
        latency_ms = (time.perf_counter() - t0) * 1000.0

        max_chars = min(MICHELANGELO_MAX_CHARS, max_tokens * 4)
        capsule_lines: List[str] = []
        total_chars = 0
        total_tokens = 0
        selected_ids: List[str] = []

        for item in packed_nodes:
            if item["polarity"] == -1 or item["node_type"] == "INHIBITS":
                line = f"[FORBIDDEN: {item['canonical_symbol']}] {item['spec_text']}"
            else:
                line = f"[{item['node_type']}:{item['canonical_symbol']}] {item['spec_text']}"

            est_tokens = max(1, (len(line) + 3) // 4)
            if total_tokens + est_tokens > max_tokens or total_chars + len(line) > max_chars:
                remaining_chars = max_chars - total_chars - 4
                if remaining_chars > 20:
                    clipped = line[:remaining_chars].rstrip() + "..."
                    capsule_lines.append(clipped)
                    selected_ids.append(str(item["node_id"]))
                    total_chars += len(clipped)
                    total_tokens += max(1, (len(clipped) + 3) // 4)
                break

            capsule_lines.append(line)
            selected_ids.append(str(item["node_id"]))
            total_chars += len(line) + (1 if len(capsule_lines) > 1 else 0)
            total_tokens += est_tokens

        if record_access and selected_ids:
            conn = self._ensure_connection()
            placeholders = ",".join("?" for _ in selected_ids)
            conn.execute(
                f"UPDATE synaptic_hypergraph_nodes SET access_count = access_count + 1 WHERE node_id IN ({placeholders});",
                selected_ids,
            )
            conn.commit()

        capsule_text = "\n".join(capsule_lines)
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
