"""Regression tests for JITJAT Core v2.1.1 deep bug fixes and algorithmic optimizations."""

from __future__ import annotations

import array as arr
import hashlib
import sqlite3
import time
from pathlib import Path

from jitjat import (
    HAS_NUMPY,
    JitJatEngine,
    SwatBusController,
    SwatKVMapper,
    close_cached_connections,
    record_outcome,
)
from jitjat.cli import handle_mcp_message
from jitjat.elastic_cortex import ElasticJitJatCortex, FacultyManifest


def test_wildcard_node_ids_survive_sql_and_bfs_traversal(tmp_path: Path) -> None:
    eng = JitJatEngine(str(tmp_path / "wc.db"))
    try:
        eng.upsert_node("AXB", "sym_axb", "start node")
        eng.upsert_node("A_B", "sym_ab", "guardrail with underscore", node_type="INHIBITS")
        eng.upsert_node("A123B", "sym_num", "numeric hop")
        eng.upsert_node("A%B", "sym_pct", "guardrail with percent", node_type="INHIBITS")
        eng.add_hyperedge(["AXB"], ["A_B"], "INHIBITS", polarity=-1, weight_w=0.9)
        eng.add_hyperedge(["AXB"], ["A123B"], "TRIGGERS", weight_w=0.9)
        eng.add_hyperedge(["A123B"], ["A%B"], "INHIBITS", polarity=-1, weight_w=0.9)

        sql_ids = {r["node_id"] for r in eng.traverse_hypergraph_sql(seed_node_id="AXB", max_hops=3)}
        bfs_ids = {r["node_id"] for r in eng.traverse_hypergraph(seed_node_id="AXB", max_hops=3)}
        assert {"AXB", "A_B", "A123B", "A%B"}.issubset(sql_ids)
        assert {"AXB", "A_B", "A123B", "A%B"}.issubset(bfs_ids)

        # Seed polarity on INHIBITS node must be -1 even without downstream edges.
        inh_seed = eng.traverse_hypergraph_sql(seed_node_id="A_B", max_hops=1)
        assert inh_seed[0]["polarity"] == -1
    finally:
        eng.close()


def test_in_memory_engine_roundtrip() -> None:
    eng = JitJatEngine(":memory:")
    try:
        eng.upsert_node("MEM-1", "mem::op", "In-memory hypergraph works cleanly", surface_aliases="memory op")
        cap = eng.query_capsule("memory op")
        assert cap["node_count"] == 1
        assert "MEM-1" not in cap["capsule_text"] or "mem::op" in cap["capsule_text"]
        assert "mem::op" in cap["capsule_text"]
    finally:
        eng.close()


def test_bm25_prioritizes_canonical_symbol_over_node_id(tmp_path: Path) -> None:
    eng = JitJatEngine(str(tmp_path / "bm25.db"))
    try:
        eng.upsert_node("zelda", "alpha::generic", "unrelated body text", surface_aliases="generic")
        eng.upsert_node("NODE-99", "Ops::zelda", "matching canonical symbol", surface_aliases="ops")
        hits = eng.search_lexicon("zelda", limit=5)
        assert hits
        assert hits[0]["node_id"] == "NODE-99"
    finally:
        eng.close()


def test_batch_insert_nodes_no_fts_dups_and_preserves_v21_columns(tmp_path: Path) -> None:
    eng = JitJatEngine(str(tmp_path / "batch.db"))
    try:
        now = int(time.time())
        sha = hashlib.sha256(b"spec").hexdigest()
        ext_row = (
            "B-1", "SPEC", "Batch::item", "src.py", "L1", "spec body", "spec sum",
            sha, 25.0, 0, "ACTIVE", now, now,
            "custom_alias_token", "MEMCELL", "ent.batch", float(now), None, None, 3, 14.0,
        )
        eng.batch_insert_nodes([ext_row])
        eng.batch_insert_nodes([ext_row])

        fts_cnt = eng._ensure_connection().execute(
            "SELECT COUNT(*) FROM synaptic_lexicon_fts WHERE node_id = 'B-1';"
        ).fetchone()[0]
        assert fts_cnt == 1

        node = eng.get_node("B-1")
        assert node is not None
        assert node["surface_aliases"] == "custom_alias_token"
        assert node["track"] == "MEMCELL"
        assert node["entity_key"] == "ent.batch"
        assert node["access_count"] == 3
        assert node["decay_half_life_days"] == 14.0

        hits = eng.search_lexicon("custom_alias_token")
        assert hits and hits[0]["node_id"] == "B-1"
    finally:
        eng.close()


def test_plasticity_ltp_decrement_recovery_and_edge_sync(tmp_path: Path) -> None:
    db = str(tmp_path / "plast_sync.db")
    eng = JitJatEngine(db)
    try:
        eng.upsert_node("PW-1", "Ops::risky_op", "Risky operation", node_type="FACULTY")
        eng.upsert_node("PW-2", "Ops::downstream", "Downstream step", node_type="TOOL")
        eng.add_hyperedge(["PW-1"], ["PW-2"], "TRIGGERS", edge_id="E-PW", weight_w=0.5)

        r_ok = record_outcome(db, "PW-1", "VERIFIED_PASS", "initial pass")
        assert r_ok["ltp_micro_units"] == 50000
        jat_after_pass = r_ok["jat_budget_pct"]

        for i in range(6):
            r_fail = record_outcome(db, "PW-1", "ERR_LOGIC_ASSERT", f"fail {i}")
        assert r_fail["ltp_micro_units"] == 0
        assert r_fail["jat_budget_pct"] == 25.0
        assert r_fail["jat_budget_pct"] > jat_after_pass
        assert r_fail["polarity"] == -1
        assert r_fail["inhibited"] is True

        # Verify hypergraph edge synced and INHIBITS edge created.
        conn = sqlite3.connect(db)
        try:
            e_row = conn.execute(
                "SELECT weight_w, polarity, logic_fail_count FROM synaptic_hypergraph_edges WHERE edge_id = 'E-PW';"
            ).fetchone()
            assert e_row is not None
            assert e_row[1] == -1
            assert e_row[2] == 6

            inh_edge = conn.execute(
                "SELECT polarity FROM synaptic_hypergraph_edges WHERE edge_id = 'EDGE-INH-PW-1';"
            ).fetchone()
            assert inh_edge is not None and inh_edge[0] == -1
        finally:
            conn.close()

        # Recover pathway: INHIBITS node must be quarantined automatically.
        r_rec = {}
        for _ in range(5):
            r_rec = record_outcome(db, "PW-1", "VERIFIED_PASS", "fixed")
        assert r_rec["polarity"] == 1

        inh_node = eng.get_node("INHIBITS-PW-1")
        assert inh_node is not None and inh_node["status"] == "QUARANTINED"
    finally:
        eng.close()
        close_cached_connections()


def test_capsule_wrapper_budget_and_qubo_pool(tmp_path: Path) -> None:
    eng = JitJatEngine(str(tmp_path / "cap_pool.db"))
    try:
        for i in range(12):
            eng.upsert_node(
                f"FAC-{i}",
                f"Ops::item_{i}",
                f"shared alpha token procedure {i}",
                node_type="FACULTY",
            )
        eng.upsert_node(
            "INH-BIG",
            "Ops::very_long_guardrail_symbol",
            "rule " + ("x" * 1300),
            node_type="INHIBITS",
        )
        cap = eng.query_capsule("shared alpha token guardrail", max_tokens=350, use_qubo=HAS_NUMPY)
        assert cap["estimated_tokens"] <= 350
        assert cap["char_count"] <= 1400
        assert "[FORBIDDEN:" in cap["capsule_text"]
    finally:
        eng.close()


def test_mcp_invalid_request_missing_id_and_swat_consumed(tmp_path: Path) -> None:
    db = str(tmp_path / "mcp_err.db")
    resp = handle_mcp_message({"jsonrpc": "2.0", "method": "tools/list"}, db)
    assert resp is not None
    assert resp["error"]["code"] == -32600

    notif = handle_mcp_message({"jsonrpc": "2.0", "method": "notifications/initialized"}, db)
    assert notif is None

    bus = SwatBusController(db_path=str(tmp_path / "swat.db"), scratch_dir=str(tmp_path / "shm"))
    try:
        vec = arr.array("f", [float(i) for i in range(8)]).tobytes()
        st = bus.stage_transfer("a", "b", vec)
        bus.consume_transfer(st["transfer_id"], st["nonce"])
        status = sqlite3.connect(str(tmp_path / "swat.db")).execute(
            "SELECT status FROM swat_transfer_ledger WHERE transfer_id = ?;",
            (st["transfer_id"],),
        ).fetchone()[0]
        assert status == "CONSUMED"
    finally:
        bus.close()

    mapper = SwatKVMapper(source_dim=(4, 4, 4), target_dim=(2, 4, 4))
    src = arr.array("f", [3.0] * 64).tobytes()
    out = arr.array("f")
    out.frombytes(mapper.project(src))
    assert len(out) == 32
    assert all(abs(v - 3.0) < 1e-5 for v in out)


def test_elastic_cortex_tier3_zero_shm_and_mount_mode(tmp_path: Path) -> None:
    shm_dir = tmp_path / "shm_test"
    cortex = ElasticJitJatCortex(db_path=":memory:", shm_dir=str(shm_dir))
    try:
        cortex.register_faculty(
            FacultyManifest("F-1", "Ops", "check", procedural_jit_payload="return True")
        )
        data = cortex.tier3_hydrate_capsule("F-1")
        assert "check" in data["capsule_text"]
        assert list(shm_dir.glob("*")) == []

        with cortex.mount_capsule("F-1") as p:
            assert p.exists()
            assert (p.stat().st_mode & 0o777) == 0o600
        assert not p.exists()
    finally:
        cortex.close()


def test_diamond_dag_bfs_linear_scaling(tmp_path: Path) -> None:
    eng = JitJatEngine(str(tmp_path / "dag.db"))
    try:
        now = int(time.time())
        rows = []
        for layer in range(4):
            for i in range(10):
                txt = f"layer{layer} node{i} dag"
                sha = hashlib.sha256(txt.encode()).hexdigest()
                rows.append((f"L{layer}-{i}", "FACULTY", f"s_{layer}_{i}", "x.py", None, txt, txt, sha, 25.0, 0, "ACTIVE", now, now))
        eng.batch_insert_nodes(rows)
        conn = eng._ensure_connection()
        er, ir = [], []
        for layer in range(3):
            for i in range(10):
                for j in range(10):
                    eid = f"E-{layer}-{i}-{j}"
                    er.append((eid, "REQUIRES", "{}", 1, 0, 0, 0, 0.8, 25.0, now, now))
                    ir.append((eid, f"L{layer}-{i}", "SOURCE_CONJUNCT", 0))
                    ir.append((eid, f"L{layer+1}-{j}", "TARGET_OUTCOME", 0))
        conn.executemany("INSERT INTO synaptic_hypergraph_edges VALUES (?,?,?,?,?,?,?,?,?,?,?)", er)
        conn.executemany("INSERT INTO synaptic_incidence VALUES (?,?,?,?)", ir)
        conn.commit()
        eng._invalidate_caches()

        # Warmup
        eng.traverse_hypergraph(seed_node_id="L0-0", max_hops=3, limit=40)
        t0 = time.perf_counter()
        for _ in range(50):
            res = eng.traverse_hypergraph(seed_node_id="L0-0", max_hops=3, limit=40)
        avg_ms = (time.perf_counter() - t0) * 1000.0 / 50
        assert len(res) == 31
        assert avg_ms < 2.0
    finally:
        eng.close()
