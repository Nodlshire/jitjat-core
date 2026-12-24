"""Tests for JITJAT Core v2.1.0 upgrades: QUBO/PLdSB, bi-temporal FadeMem, trace/diff CLI, jitjat-mcp & bridges."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from jitjat import (
    HAS_NUMPY,
    CrewAIJitJatMiddleware,
    HermesJitJatBridge,
    JitJatEngine,
    LangGraphJitJatRetriever,
    __version__,
    compute_fademem_weight,
    pack_capsule_type_aware_qubo,
)
from jitjat.cli import main as cli_main
from jitjat.cli import mcp_main
from jitjat import qubo as qubo_mod


def test_version_is_2_1_0() -> None:
    assert __version__ == "2.1.0"


def test_qubo_pldsb_determinism_and_priority(monkeypatch: pytest.MonkeyPatch) -> None:
    cand_ids = ["INV-1", "FAC-1", "TOOL-1", "LOG-DUP-1", "LOG-DUP-2"]
    node_types = ["INVARIANT", "FACULTY", "TOOL", "LOG", "LOG"]
    polarities = [-1.0, 1.0, 1.0, 1.0, 1.0]
    rel_scores = [0.6, 0.9, 0.85, 0.5, 0.49]
    cand_tokens = [40.0, 70.0, 60.0, 80.0, 80.0]
    cand_texts = [
        "never drop production ledger table",
        "sql audit migration schema check",
        "run sqlite wal snapshot verifier",
        "duplicate verbose log line about wal audit migration",
        "duplicate verbose log line about wal audit migration",
    ]

    if HAS_NUMPY:
        res1 = pack_capsule_type_aware_qubo(
            rel_scores=rel_scores,
            cand_vecs=None,
            cand_tokens=cand_tokens,
            cand_ids=cand_ids,
            node_types=node_types,
            polarities=polarities,
            cand_texts=cand_texts,
            budget=250.0,
            tau_lead=0.65,
            seed=42,
        )
        res2 = pack_capsule_type_aware_qubo(
            rel_scores=rel_scores,
            cand_vecs=None,
            cand_tokens=cand_tokens,
            cand_ids=cand_ids,
            node_types=node_types,
            polarities=polarities,
            cand_texts=cand_texts,
            budget=250.0,
            tau_lead=0.65,
            seed=42,
        )
        assert res1["packer"] == "qubo-pldsb"
        assert res1["selected_ids"] == res2["selected_ids"]
        assert res1["selected_ids"][0] == "INV-1"
        assert res1["tokens"] <= 250.0
        assert not ("LOG-DUP-1" in res1["selected_ids"] and "LOG-DUP-2" in res1["selected_ids"])

    # Verify graceful fallback when NumPy is absent.
    monkeypatch.setattr(qubo_mod, "HAS_NUMPY", False)
    fallback = pack_capsule_type_aware_qubo(
        rel_scores=rel_scores,
        cand_vecs=None,
        cand_tokens=cand_tokens,
        cand_ids=cand_ids,
        node_types=node_types,
        polarities=polarities,
        cand_texts=cand_texts,
        budget=250.0,
    )
    assert fallback["packer"] == "greedy"
    assert fallback["selected_ids"][0] == "INV-1"
    assert fallback["tokens"] <= 250.0
    assert not ("LOG-DUP-1" in fallback["selected_ids"] and "LOG-DUP-2" in fallback["selected_ids"])


def test_bitemporal_superseding_and_fademem_decay(tmp_path: Path) -> None:
    db = str(tmp_path / "temporal.db")
    engine = JitJatEngine(db)
    try:
        now = time.time()
        old_ts = int(now - 90 * 86400)

        engine.upsert_node(
            node_id="FACT-V1",
            canonical_symbol="policy_timeout_v1",
            spec_text="timeout retry limit is 10 seconds for api",
            node_type="SPEC",
            track="MEMCELL",
            entity_key="api.timeout",
            updated_at=old_ts,
            decay_half_life_days=30.0,
        )
        engine.upsert_node(
            node_id="FACT-V2",
            canonical_symbol="policy_timeout_v2",
            spec_text="timeout retry limit is 30 seconds for api",
            node_type="SPEC",
            track="MEMCELL",
            entity_key="api.timeout",
            updated_at=int(now),
            decay_half_life_days=30.0,
        )
        engine.upsert_node(
            node_id="INH-PIN",
            canonical_symbol="forbid_timeout_bypass",
            spec_text="never disable timeout retry limit on api",
            node_type="INHIBITS",
            track="VERBATIM",
            updated_at=old_ts,
            decay_half_life_days=1.0,  # Should be forced to NULL (infinite)
        )

        old_row = engine.get_node("FACT-V1")
        inh_row = engine.get_node("INH-PIN")
        assert old_row is not None
        assert old_row["superseded_by"] == "FACT-V2"
        assert old_row["valid_until"] is not None
        assert inh_row is not None
        assert inh_row["decay_half_life_days"] is None

        # FadeMem decay: polarity=-1 invariant stays at 1.0 even after 90 days.
        assert compute_fademem_weight(old_ts, polarity=-1, node_type="INHIBITS", decay_half_life_days=5.0, now_ts=now) == 1.0
        assert compute_fademem_weight(old_ts, polarity=1, node_type="SPEC", decay_half_life_days=30.0, now_ts=now) < 0.2

        # Active capsule excludes superseded FACT-V1 and pins INH-PIN first.
        cap = engine.query_capsule("timeout retry limit api", use_qubo=HAS_NUMPY)
        ids = [n["node_id"] for n in cap["nodes"]]
        assert "FACT-V1" not in ids
        assert "FACT-V2" in ids
        assert ids[0] == "INH-PIN"

        # Trace reports the excluded superseded node.
        tr = engine.trace_query("timeout retry limit api")
        excluded_ids = [e["node_id"] for e in tr["excluded_temporal"]]
        assert "FACT-V1" in excluded_ids
    finally:
        engine.close()


def test_cli_trace_and_diff_roundtrip(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "cli_obs.db")
    snap_a = tmp_path / "snap_a.jsonl"
    snap_b = tmp_path / "snap_b.jsonl"

    engine = JitJatEngine(db)
    try:
        engine.upsert_node(
            node_id="N-1",
            canonical_symbol="wal_check",
            spec_text="verify sqlite wal journal mode",
            node_type="FACULTY",
            entity_key="sqlite.wal",
        )
    finally:
        engine.close()

    assert cli_main(["diff", "--export", str(snap_a), "--db", db]) == 0
    capsys.readouterr()

    engine = JitJatEngine(db)
    try:
        engine.supersede_node(
            old_node_id="N-1",
            new_node_id="N-2",
            canonical_symbol="wal_check_v2",
            spec_text="verify sqlite wal journal mode and mmap 256mb",
        )
    finally:
        engine.close()

    assert cli_main(["diff", "--export", str(snap_b), "--db", db]) == 0
    capsys.readouterr()

    assert cli_main(["diff", str(snap_a), str(snap_b), "--json"]) == 0
    diff_out = json.loads(capsys.readouterr().out)
    assert diff_out["added"] == ["N-2"]
    assert diff_out["superseded"][0]["node_id"] == "N-1"
    assert diff_out["superseded"][0]["new_superseded_by"] == "N-2"

    assert cli_main(["trace", "sqlite wal journal", "--db", db, "--json"]) == 0
    trace_out = json.loads(capsys.readouterr().out)
    assert trace_out["node_count"] >= 1
    assert any(e["node_id"] == "N-1" for e in trace_out["excluded_temporal"])


def test_jitjat_mcp_entrypoint_stdio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "mcp_entry.db")
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "jitjat_stats", "arguments": {}}},
    ]
    fake_stdin = io.StringIO("\n".join(json.dumps(r) for r in requests) + "\n")
    monkeypatch.setattr(sys, "stdin", fake_stdin)

    rc = mcp_main(["--db", db])
    assert rc == 0
    lines = [json.loads(line) for line in capsys.readouterr().out.strip().splitlines()]
    assert len(lines) == 3
    assert lines[0]["result"]["serverInfo"]["version"] == "2.1.0"
    assert len(lines[1]["result"]["tools"]) == 4
    stats = json.loads(lines[2]["result"]["content"][0]["text"])
    assert stats["nodes"] == 0


def test_bridges_smoke(tmp_path: Path) -> None:
    db = str(tmp_path / "bridges.db")

    hermes = HermesJitJatBridge(db_path=db, use_qubo=HAS_NUMPY)
    inh_id = hermes.register_guardrail("no_raw_push", "Never push without local review")
    assert inh_id.startswith("INHIBITS-")

    cap_h = hermes.before_turn("raw push review")
    assert cap_h["estimated_tokens"] <= 350
    assert "no_raw_push" in cap_h["capsule_text"]
    fb_h = hermes.after_tool("hermes:push_check", "VERIFIED_PASS")
    assert fb_h["weight_after"] > fb_h["weight_before"]

    lg = LangGraphJitJatRetriever(db_path=db, use_qubo=HAS_NUMPY)
    state_out = lg({"query": "raw push review", "step": 1})
    assert "jitjat_capsule" in state_out
    assert state_out["jitjat_meta"]["estimated_tokens"] <= 350
    docs = lg.invoke("raw push review")
    assert len(docs) == 1 and "page_content" in docs[0]

    crew = CrewAIJitJatMiddleware(db_path=db, use_qubo=HAS_NUMPY)
    wrapped = crew.wrap_task(
        pathway_key="crew:review_task",
        task_description="raw push review",
        fn=lambda ctx: f"ok:{len(ctx)}",
    )
    assert wrapped["output"].startswith("ok:")
    assert wrapped["feedback"]["outcome_class"] == "VERIFIED_PASS"
