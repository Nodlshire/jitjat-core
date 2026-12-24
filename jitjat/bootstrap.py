"""JITJAT Substrate Schema Bootstrap & Invariant Initializer.

Initializes the N-ary SQLite WAL hypergraph schema, FTS5 lexical index,
and bounded plasticity tables with memory-mapped I/O and covering indexes.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

DEFAULT_BUSY_TIMEOUT_MS = 30000
DEFAULT_MMAP_BYTES = 268435456  # 256 MB


def configure_connection(conn: sqlite3.Connection) -> sqlite3.Connection:
    """Apply WAL, mmap, and concurrency pragmas to an open SQLite connection."""
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute(f"PRAGMA mmap_size = {DEFAULT_MMAP_BYTES};")
    conn.execute(f"PRAGMA busy_timeout = {DEFAULT_BUSY_TIMEOUT_MS};")
    conn.execute("PRAGMA cache_size = -64000;")
    conn.execute("PRAGMA temp_store = MEMORY;")
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_substrate_schema(db_path: str = "jitjat_cortex.db") -> None:
    """Initialize the N-ary SQLite WAL hypergraph schema and indexes."""
    if db_path != ":memory:":
        parent = Path(db_path).expanduser().resolve().parent
        os.makedirs(parent, exist_ok=True)

    conn = sqlite3.connect(db_path, timeout=30.0)
    try:
        configure_connection(conn)
        cur = conn.cursor()

        # 1. N-ary Hypergraph Nodes (with bi-temporal & FadeMem columns)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS synaptic_hypergraph_nodes (
                node_id TEXT PRIMARY KEY,
                node_type TEXT NOT NULL CHECK (
                    node_type IN (
                        'SPEC', 'FACULTY', 'INVARIANT', 'TOOL',
                        'TEST_GATE', 'CONCEPT', 'HEURISTIC', 'INHIBITS', 'LOG'
                    )
                ),
                canonical_symbol TEXT NOT NULL UNIQUE,
                source_path TEXT,
                ast_locator TEXT,
                spec_text TEXT NOT NULL,
                spec_summary TEXT NOT NULL DEFAULT '',
                content_sha256 TEXT NOT NULL,
                base_jat_pct REAL NOT NULL DEFAULT 25.0,
                ltp_micro_units INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (
                    status IN ('ACTIVE', 'PROBATIONARY', 'QUARANTINED')
                ),
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                track TEXT NOT NULL DEFAULT 'VERBATIM',
                entity_key TEXT,
                valid_from REAL,
                valid_until REAL,
                superseded_by TEXT,
                access_count INTEGER NOT NULL DEFAULT 0,
                decay_half_life_days REAL
            );
        """)
        # Safe backward-compatible migrations for pre-v2.1.0 databases
        existing_cols = {
            str(r[1])
            for r in cur.execute("PRAGMA table_info(synaptic_hypergraph_nodes);").fetchall()
        }
        migrations = [
            ("track", "TEXT NOT NULL DEFAULT 'VERBATIM'"),
            ("entity_key", "TEXT"),
            ("valid_from", "REAL"),
            ("valid_until", "REAL"),
            ("superseded_by", "TEXT"),
            ("access_count", "INTEGER NOT NULL DEFAULT 0"),
            ("decay_half_life_days", "REAL"),
        ]
        for col_name, col_def in migrations:
            if col_name not in existing_cols:
                cur.execute(
                    f"ALTER TABLE synaptic_hypergraph_nodes ADD COLUMN {col_name} {col_def};"
                )

        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_synaptic_nodes_type "
            "ON synaptic_hypergraph_nodes(node_type, status);"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_synaptic_nodes_hash "
            "ON synaptic_hypergraph_nodes(content_sha256);"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_synaptic_nodes_updated "
            "ON synaptic_hypergraph_nodes(updated_at DESC);"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_synaptic_nodes_entity "
            "ON synaptic_hypergraph_nodes(entity_key, valid_until);"
        )

        # 2. Clause-Gated Hyperedges
        cur.execute("""
            CREATE TABLE IF NOT EXISTS synaptic_hypergraph_edges (
                edge_id TEXT PRIMARY KEY,
                relation_type TEXT NOT NULL CHECK (
                    relation_type IN (
                        'REQUIRES', 'ENFORCES', 'TRIGGERS',
                        'FALSIFIES', 'INHIBITS', 'COMPILES_TO', 'ASSOCIATIVE'
                    )
                ),
                guard_predicate_json TEXT NOT NULL DEFAULT '{}',
                polarity INTEGER NOT NULL DEFAULT 1 CHECK (polarity IN (-1, 1)),
                ltp_micro_units INTEGER NOT NULL DEFAULT 0,
                success_count INTEGER NOT NULL DEFAULT 0,
                logic_fail_count INTEGER NOT NULL DEFAULT 0,
                weight_w REAL NOT NULL DEFAULT 0.5000 CHECK (weight_w >= -1.0 AND weight_w <= 1.0),
                jat_elastic_pct REAL NOT NULL DEFAULT 25.0,
                last_activated_at INTEGER NOT NULL,
                created_at INTEGER NOT NULL
            );
        """)
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_synaptic_edges_weight "
            "ON synaptic_hypergraph_edges(weight_w DESC);"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_synaptic_edges_relation "
            "ON synaptic_hypergraph_edges(relation_type);"
        )

        # 3. N-ary Hypergraph Incidence Table
        cur.execute("""
            CREATE TABLE IF NOT EXISTS synaptic_incidence (
                edge_id TEXT NOT NULL REFERENCES synaptic_hypergraph_edges(edge_id) ON DELETE CASCADE,
                node_id TEXT NOT NULL REFERENCES synaptic_hypergraph_nodes(node_id) ON DELETE CASCADE,
                incident_role TEXT NOT NULL CHECK (
                    incident_role IN (
                        'SOURCE_CONJUNCT', 'TARGET_OUTCOME',
                        'INHIBITOR_GATE', 'VERIFIER_GATE'
                    )
                ),
                evaluation_order INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (edge_id, node_id, incident_role)
            );
        """)
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_synaptic_incidence_node "
            "ON synaptic_incidence(node_id, incident_role, edge_id);"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_synaptic_incidence_edge "
            "ON synaptic_incidence(edge_id, incident_role, node_id);"
        )

        # 4. FTS5 Lexical Surface Index (BM25 Anchor)
        cur.execute("""
            CREATE VIRTUAL TABLE IF NOT EXISTS synaptic_lexicon_fts USING fts5(
                node_id UNINDEXED,
                canonical_symbol,
                surface_aliases,
                spec_summary,
                tokenize = 'porter unicode61 remove_diacritics 1'
            );
        """)

        # 5. Bounded Plasticity State & Outcome Ledger
        cur.execute("""
            CREATE TABLE IF NOT EXISTS pathway_plasticity_state (
                pathway_key TEXT PRIMARY KEY,
                success_count INTEGER NOT NULL DEFAULT 0,
                failure_count INTEGER NOT NULL DEFAULT 0,
                consecutive_failures INTEGER NOT NULL DEFAULT 0,
                ltp_micro_units INTEGER NOT NULL DEFAULT 0,
                weight_w REAL NOT NULL DEFAULT 0.5,
                polarity INTEGER NOT NULL DEFAULT 1,
                jat_budget_pct REAL NOT NULL DEFAULT 25.0,
                macro_compiled INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL
            );
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS outcome_ledger (
                outcome_id TEXT PRIMARY KEY,
                pathway_key TEXT NOT NULL,
                outcome_class TEXT NOT NULL,
                weight_before REAL NOT NULL,
                weight_after REAL NOT NULL,
                polarity INTEGER NOT NULL,
                delta_ltp INTEGER NOT NULL,
                reason TEXT,
                created_at INTEGER NOT NULL
            );
        """)
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_outcome_ledger_created "
            "ON outcome_ledger(created_at DESC);"
        )

        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    init_substrate_schema()
    print("JITJAT N-ary hypergraph schema initialized.")
