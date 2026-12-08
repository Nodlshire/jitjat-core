"""Tests for the N-ary SQLite WAL hypergraph engine."""

import sqlite3
import time
from pathlib import Path

from jitjat.engine import MICHELANGELO_MAX_TOKENS, JitJatEngine


def test_wal_mode_and_no_legacy_tables(tmp_path: Path) -> None:
    db_file = tmp_path / "hypergraph.db"
    engine = JitJatEngine(str(db_file))
    try:
        engine.upsert_node("FAC-1", "Alpha::check", "Check alpha invariant", node_type="FACULTY")
        conn = sqlite3.connect(str(db_file))
        try:
            mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table';"
                ).fetchall()
            }
        finally:
            conn.close()

        assert mode.lower() == "wal"
        assert "synaptic_hypergraph_nodes" in tables
        assert "synaptic_hypergraph_edges" in tables
        assert "synaptic_incidence" in tables
        assert "synaptic_lexicon_fts" in tables
        assert not any(t.startswith("willow_") for t in tables)
    finally:
        engine.close()


def test_cycle_safe_recursive_cte_and_sub_2_5ms_latency(tmp_path: Path) -> None:
    db_file = tmp_path / "cyclic.db"
    engine = JitJatEngine(str(db_file))
    try:
        for i in range(4):
            engine.upsert_node(
                node_id=f"N-{i}",
                canonical_symbol=f"Cycle::node_{i}",
                spec_text=f"Cycle node {i} verification rule",
                surface_aliases=f"cycle node {i} verification",
            )
        # Deliberate 3-node cycle + 4th node
        engine.add_hyperedge(["N-0"], ["N-1"], relation_type="REQUIRES", edge_id="E-01", weight_w=0.9)
        engine.add_hyperedge(["N-1"], ["N-2"], relation_type="REQUIRES", edge_id="E-12", weight_w=0.9)
        engine.add_hyperedge(["N-2"], ["N-0"], relation_type="REQUIRES", edge_id="E-20", weight_w=0.9)
        engine.add_hyperedge(["N-2"], ["N-3"], relation_type="ENFORCES", edge_id="E-23", weight_w=0.8)

        # Warmup
        engine.query_capsule("cycle node 0 verification", max_hops=4)

        t0 = time.perf_counter()
        capsule = engine.query_capsule("cycle node 0 verification", max_hops=4)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        found_ids = {n["node_id"] for n in capsule["nodes"]}
        assert {"N-0", "N-1", "N-2", "N-3"}.issubset(found_ids)
        assert capsule["estimated_tokens"] <= MICHELANGELO_MAX_TOKENS
        assert elapsed_ms < 2.5
    finally:
        engine.close()


def test_fts5_ranking_and_inhibitor_priority(tmp_path: Path) -> None:
    db_file = tmp_path / "fts.db"
    engine = JitJatEngine(str(db_file))
    try:
        engine.upsert_node(
            "FAC-DEPLOY",
            "Ops::deploy_canary",
            "Deploy canary build with health check",
            surface_aliases="deploy canary release",
        )
        engine.upsert_node(
            "INV-NO-DROP",
            "Ops::forbid_unverified_drop",
            "Never drop production tables without snapshot",
            node_type="INHIBITS",
            surface_aliases="drop production table",
        )
        engine.add_hyperedge(
            source_ids=["FAC-DEPLOY"],
            target_ids=["INV-NO-DROP"],
            relation_type="INHIBITS",
            edge_id="E-INHIBIT",
            weight_w=0.9,
            polarity=-1,
            inhibitor_ids=["INV-NO-DROP"],
        )

        hits = engine.search_lexicon("deploy canary")
        assert hits and hits[0]["node_id"] == "FAC-DEPLOY"

        capsule = engine.query_capsule("deploy canary")
        assert "[FORBIDDEN:" in capsule["capsule_text"]
    finally:
        engine.close()
