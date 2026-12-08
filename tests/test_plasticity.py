"""Tests for the 4 Bounded Plasticity Laws."""

from pathlib import Path

from jitjat.plasticity import (
    compute_bayesian_oja_weight,
    compute_elastic_jat_budget,
    get_forbidden_pathways,
    record_outcome,
)


def test_law1_transient_env_fault_immunity(tmp_path: Path) -> None:
    db_path = str(tmp_path / "plasticity.db")
    r1 = record_outcome(db_path, "api_call", "VERIFIED_PASS")
    r2 = record_outcome(db_path, "api_call", "ERR_ENV_TRANSIENT", reason="HTTP 503 timeout")
    assert r2["weight_after"] == r1["weight_after"]
    assert r2["delta_ltp"] == 0
    assert r2["polarity"] == 1


def test_law2_and_law4_bayesian_oja_and_jat_contraction(tmp_path: Path) -> None:
    db_path = str(tmp_path / "oja.db")
    assert compute_bayesian_oja_weight(0, 0) == 0.5
    assert compute_elastic_jat_budget(0) == 25.0

    last = {}
    for _ in range(6):
        last = record_outcome(db_path, "build_kernel", "VERIFIED_PASS")
    assert last["weight_after"] > 0.75
    assert last["jat_budget_pct"] < 15.0
    assert last["macro_compiled"] == 1


def test_law3_inhibitory_synapse_inversion(tmp_path: Path) -> None:
    db_path = str(tmp_path / "inhibits.db")
    # 3+ consecutive logic failures drive Bayesian-Oja weight below 0.15 and invert polarity
    for _ in range(3):
        res = record_outcome(
            db_path,
            "unsafe_eval",
            "ERR_LOGIC_ASSERT",
            reason="Assertion failed on untrusted input",
        )
    assert res["weight_after"] < 0.15
    assert res["polarity"] == -1
    assert res["inhibited"] is True

    forbidden = get_forbidden_pathways(db_path)
    assert any("unsafe_eval" in item for item in forbidden)
