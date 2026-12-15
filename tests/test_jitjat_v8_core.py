import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from jitjat_core import JITJATEngine, __version__, anchor_exact_calendar


def _make_eng():
    return JITJATEngine(":memory:", allow_model_download=True)


def test_exact_calendar_anchoring():
    out = anchor_exact_calendar("Joanna finished her screenplay last Friday.", "23 January 2022")
    assert "21 January 2022" in out
    out2 = anchor_exact_calendar("John joined the group a week ago.", "1 January 2023")
    assert "25 December 2022" in out2


def test_trivial_pass_update_and_cascade_invalidation():
    eng = _make_eng()
    eng.remember("Alice lives in London.", entity_key="alice:city", event_date="2025-01-10", session_id="s1")
    eng.remember("Alice commutes via London Underground.", entity_key="alice:commute", depends_on=["alice:city"], event_date="2025-01-12", session_id="s1")

    # Trivial-pass pre-check: MUST recall original facts BEFORE mutation!
    pre = eng.recall("Where does Alice live and how does she commute?")
    assert "London" in pre["context_block"]
    assert "London Underground" in pre["context_block"]

    # Mutation: Alice moves -> city superseded AND dependent commute cascade-invalidated
    upd = eng.remember("Alice moved permanently to Edinburgh.", entity_key="alice:city", event_date="2026-06-01", session_id="s2")
    assert upd["op"] == "UPDATE"
    assert len(upd["superseded_ids"]) == 1
    assert len(upd["cascaded_invalidations"]) == 1

    post = eng.recall("Where does Alice live and how does she commute?")
    assert "Edinburgh" in post["context_block"]
    assert "London Underground" not in post["context_block"]


def test_trivial_pass_explicit_forget():
    eng = _make_eng()
    eng.remember("Client Acme phone is 07700-900123.", entity_key="acme:phone", session_id="s1")
    assert "07700-900123" in eng.recall("Client Acme phone")["context_block"]

    res = eng.forget("acme:phone")
    assert len(res["deleted_ids"]) == 1
    post = eng.recall("Client Acme phone")
    assert "07700-900123" not in post["context_block"]
    assert post["abstain_recommended"] is True


def test_source_withdrawal_purges_derived_ghosts_only():
    eng = _make_eng()
    eng.register_raw_source("doc:nda_v1", "Confidential clause: Acme penalty cap is £50,000.")
    eng.remember("Derived summary: Acme penalty cap is £50,000.", entity_key="acme:cap", derived_from_sources=["doc:nda_v1"], source_id="doc:nda_v1", kind="MEMCELL")
    eng.remember("Unrelated fact: Acme office is in Leeds.", entity_key="acme:office", source_id="doc:public_bio")

    assert "50,000" in eng.recall("Acme penalty cap", hydrate_sources=True)["context_block"]
    w = eng.withdraw_source("doc:nda_v1")
    assert len(w["withdrawn_mem_ids"]) == 1
    assert "50,000" not in eng.recall("Acme penalty cap")["context_block"]
    assert "Leeds" in eng.recall("Where is Acme office?")["context_block"]


def test_refuted_memory_excluded_dejavubench_guard():
    eng = _make_eng()
    m = eng.remember("Incorrect lesson: send cold links in Touch 1.", entity_key="lesson:touch1", verification_status="UNVERIFIED")
    assert "cold links" in eng.recall("Touch 1 cold links")["context_block"]
    eng.set_verification_status(m["mem_id"], "REFUTED")
    assert "cold links" not in eng.recall("Touch 1 cold links")["context_block"]


def test_scope_isolation_prevents_cross_workflow_collision():
    eng = _make_eng()
    eng.remember("Client A private settlement is £120,000.", scope="tenant_a", entity_key="deal:amount")
    eng.remember("Client B private settlement is £15,000.", scope="tenant_b", entity_key="deal:amount")
    ra = eng.recall("private settlement amount", scope="tenant_a")
    rb = eng.recall("private settlement amount", scope="tenant_b")
    assert "120,000" in ra["context_block"] and "15,000" not in ra["context_block"]
    assert "15,000" in rb["context_block"] and "120,000" not in rb["context_block"]


def test_governing_rule_uncompressed_and_pinned_first():
    eng = _make_eng()
    for i in range(6):
        eng.remember(f"Client archive batch #{i} metadata logged for GDPR valuation.", session_id=f"s{i}")
    eng.pin_invariant("GOVERNING RULE: Never upload raw unredacted client files publicly under GDPR.", tags=["gdpr", "client", "files"])
    rec = eng.recall("GDPR client archive files upload", budget_tokens=110)
    assert rec["memories"][0]["polarity"] == -1
    assert "GOVERNING RULE (-1)" in rec["context_block"].splitlines()[0]


def test_trace_and_live_mcp_v8_with_overreach_scope_guard():
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    proc = subprocess.Popen(
        [sys.executable, "-m", "jitjat_core.mcp_server", "--db", ":memory:", "--allowed-scopes", "work", "--no-download"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env={"PYTHONPATH": src_dir, "PATH": ""},
    )
    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "jitjat_remember", "arguments": {"text": "Ship v8 next month.", "scope": "work", "event_date": "10 December 2026", "entity_key": "release:date"}}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "jitjat_remember", "arguments": {"text": "Unauthorized write", "scope": "admin_secret"}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "jitjat_trace", "arguments": {"query": "When do we ship v8?", "scope": "work"}}},
    ]
    out, err = proc.communicate("\n".join(json.dumps(r) for r in reqs) + "\n", timeout=15)
    assert proc.returncode == 0, f"MCP stderr: {err}"
    resps = [json.loads(ln) for ln in out.strip().splitlines()]
    assert resps[0]["result"]["serverInfo"]["version"] == "8.4.0"
    assert __version__ == "8.4.0"
    assert "error" in resps[2] and resps[2]["error"]["code"] == -32003  # OverReach scope write blocked!
    tr = json.loads(resps[3]["result"]["content"][0]["text"])
    assert tr["selected_count"] == 1
    assert "January 2027" in tr["candidates"][0]["preview"]


def test_v84_neural_fusion_lifts_semantic_paraphrase_over_lexical_noise():
    import numpy as np

    def mock_neural_embed(texts: list[str]) -> np.ndarray:
        vecs = np.zeros((len(texts), 4), dtype=np.float32)
        for i, t in enumerate(texts):
            tl = t.lower()
            if "marathon" in tl or "5k" in tl or "personal best" in tl or "race time" in tl:
                vecs[i] = [0.98, 0.10, 0.05, 0.05]
            elif "coffee" in tl or "espresso" in tl:
                vecs[i] = [0.05, 0.98, 0.05, 0.05]
            else:
                vecs[i] = [0.10, 0.10, 0.90, 0.10]
        return vecs

    eng = JITJATEngine(":memory:", embed_fn=mock_neural_embed, use_local_embedder=False)
    eng.remember("I finished the charity 5K in 22 minutes flat.", session_id="s_run", event_date="2023/05/20", speaker="user")
    eng.remember("My best friend recommended a new espresso machine.", session_id="s_cof", event_date="2023/05/21", speaker="user")
    for k in range(8):
        eng.remember(f"Routine log entry {k} about daily errands.", session_id=f"s_noise_{k}", event_date="2023/05/22", speaker="assistant")

    ranked_sids, _ = eng.rank_sessions("What was my fastest race time?")
    assert ranked_sids[0][0] == "s_run"

    rec = eng.recall("What was my fastest race time?", budget_tokens=850)
    assert "[VERBATIM #" not in rec["context_block"]
    assert "[SPEAKER:" not in rec["context_block"]
    assert "[2023/05/20] user:" in rec["context_block"]
    assert "22 minutes" in rec["context_block"]
    assert rec["tokens_used"] < 200


def test_v84_compact_packing_preserves_governing_rule_header():
    eng = _make_eng()
    eng.pin_invariant("NEVER expose customer SSNs externally.", entity_key="pol:ssn")
    eng.remember("Customer profile updated.", session_id="s1", event_date="2026-01-05", speaker="user")
    rec = eng.recall("customer SSNs externally", budget_tokens=300)
    first_line = rec["context_block"].splitlines()[0]
    assert first_line.startswith("[GOVERNING RULE (-1)]")
    assert "NEVER expose customer SSNs externally." in first_line
