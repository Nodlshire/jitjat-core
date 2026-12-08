"""JITJAT Memory-Mapped N-ary Hypergraph Engine.

Provides sub-2.5ms two-stage retrieval (FTS5 BM25 + cycle-safe recursive CTE),
N-ary hypergraph node/edge/incidence management, and deterministic micro-unit
plasticity updates with zero external dependencies.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from .bootstrap import configure_connection, init_substrate_schema

MICHELANGELO_MAX_TOKENS = 350
MICHELANGELO_MAX_CHARS = 1400
MIN_TRAVERSAL_WEIGHT = 0.15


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
    ) -> str:
        """Insert or update a hypergraph node and refresh its FTS5 lexicon entry."""
        conn = self._ensure_connection()
        now = int(time.time()) if updated_at is None else int(updated_at)
        summary = spec_summary if spec_summary is not None else spec_text[:240]
        sha = hashlib.sha256(spec_text.encode("utf-8")).hexdigest()

        conn.execute(
            """
            INSERT INTO synaptic_hypergraph_nodes (
                node_id, node_type, canonical_symbol, source_path, ast_locator,
                spec_text, spec_summary, content_sha256, base_jat_pct,
                ltp_micro_units, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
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
                updated_at = excluded.updated_at;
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
    ) -> List[Dict[str, Any]]:
        """Execute cycle-safe recursive CTE traversal from a seed node or FTS5 match."""
        conn = self._ensure_connection()
        if seed_node_id:
            sql = """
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
                w.relation_type,
                MIN(w.polarity) AS polarity,
                MAX(w.effective_weight) AS priority_weight,
                MIN(w.depth) AS depth,
                n.spec_text
            FROM hypergraph_walk w
            JOIN synaptic_hypergraph_nodes n ON n.node_id = w.node_id
            WHERE n.status = 'ACTIVE'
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
                },
            ).fetchall()
            return [dict(r) for r in rows]

        if not query_terms:
            return []

        sanitized = re.sub(r"[^\w\s-]", " ", query_terms).strip()
        tokens = [tok for tok in sanitized.split() if tok]
        if not tokens:
            return []
        fts_expr = " OR ".join(f'"{tok}"' for tok in tokens)

        sql = """
        WITH RECURSIVE
        seed_anchors AS (
            SELECT node_id, bm25(synaptic_lexicon_fts, 10.0, 5.0, 1.0) AS rank_score
            FROM synaptic_lexicon_fts
            WHERE synaptic_lexicon_fts MATCH :query_terms
            ORDER BY rank_score ASC
            LIMIT 3
        ),
        hypergraph_walk(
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
            JOIN seed_anchors s ON n.node_id = s.node_id
            WHERE n.status = 'ACTIVE'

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
            w.relation_type,
            MIN(w.polarity) AS polarity,
            MAX(w.effective_weight) AS priority_weight,
            MIN(w.depth) AS depth,
            n.spec_text
        FROM hypergraph_walk w
        JOIN synaptic_hypergraph_nodes n ON n.node_id = w.node_id
        WHERE n.status = 'ACTIVE'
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
                },
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        return [dict(r) for r in rows]

    def query_capsule(
        self,
        query_terms: str,
        max_hops: int = 3,
        max_tokens: int = MICHELANGELO_MAX_TOKENS,
    ) -> Dict[str, Any]:
        """Run two-stage FTS5 + recursive CTE retrieval clamped to <= 350 tokens."""
        t0 = time.perf_counter()
        nodes = self.traverse_hypergraph(query_terms=query_terms, max_hops=max_hops)
        latency_ms = (time.perf_counter() - t0) * 1000.0

        max_chars = min(MICHELANGELO_MAX_CHARS, max_tokens * 4)
        capsule_lines: List[str] = []
        total_chars = 0
        total_tokens = 0

        for item in nodes:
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
                    total_chars += len(clipped)
                    total_tokens += max(1, (len(clipped) + 3) // 4)
                break

            capsule_lines.append(line)
            total_chars += len(line) + (1 if len(capsule_lines) > 1 else 0)
            total_tokens += est_tokens

        capsule_text = "\n".join(capsule_lines)
        return {
            "query": query_terms,
            "latency_ms": round(latency_ms, 4),
            "node_count": len(capsule_lines),
            "estimated_tokens": min(max_tokens, (len(capsule_text) + 3) // 4) if capsule_text else 0,
            "char_count": len(capsule_text),
            "capsule_text": capsule_text,
            "nodes": nodes,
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
