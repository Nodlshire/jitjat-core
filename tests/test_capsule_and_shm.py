"""Tests for Michelangelo <=350-token capsules, 3-tier hydration, and /dev/shm cleanup."""

import json
from pathlib import Path

from jitjat.elastic_cortex import (
    MICHELANGELO_MAX_CHARS,
    MICHELANGELO_MAX_TOKENS,
    ElasticJitJatCortex,
    FacultyManifest,
    clamp_to_michelangelo,
    estimate_tokens,
)


def test_michelangelo_350_token_clamp() -> None:
    huge_text = "word " * 1000  # 5,000 chars ~ 1,250 tokens
    clamped = clamp_to_michelangelo(huge_text, max_tokens=MICHELANGELO_MAX_TOKENS)
    assert len(clamped) <= MICHELANGELO_MAX_CHARS
    assert estimate_tokens(clamped) <= MICHELANGELO_MAX_TOKENS
    assert clamped.endswith("...")


def test_dev_shm_mount_and_zero_byte_unlink(tmp_path: Path) -> None:
    shm_dir = tmp_path / "shm_capsules"
    cortex = ElasticJitJatCortex(db_path=str(tmp_path / "cortex.db"), shm_dir=str(shm_dir))
    try:
        cortex.register_faculty(
            FacultyManifest(
                faculty_id="FAC-SHM-01",
                domain="Systems",
                symbol_name="shm_guard",
                affordance="guard_ram() -> bool",
                wisdom_heuristics=["Always unlink volatile capsules"],
                negative_invariants=["Never leave stale state in /dev/shm"],
                procedural_jit_payload="x = " + ("A" * 3000),
            )
        )

        # Tier 1 & Tier 2
        t1 = cortex.tier1_index_search("Systems")
        assert len(t1) == 1 and t1[0]["faculty_id"] == "FAC-SHM-01"
        t2 = cortex.tier2_timeline_slice("Systems")
        assert len(t2) == 1 and t2[0]["jat_ratio_percent"] == 25

        # Context manager mounts then unlinks cleanly
        with cortex.mount_capsule("FAC-SHM-01") as cap_path:
            assert cap_path.exists()
            payload = json.loads(cap_path.read_text(encoding="utf-8"))
            assert payload["estimated_tokens"] <= MICHELANGELO_MAX_TOKENS
            assert len(payload["capsule_text"]) <= MICHELANGELO_MAX_CHARS

        assert not cap_path.exists()
        residual = list(shm_dir.glob("*"))
        assert residual == []

        # Tier 3 hydration also leaves 0 bytes
        hydrated = cortex.tier3_hydrate_capsule("FAC-SHM-01")
        assert hydrated["estimated_tokens"] <= MICHELANGELO_MAX_TOKENS
        assert list(shm_dir.glob("*")) == []
    finally:
        cortex.close()


def test_two_way_elastic_compaction_and_reexpansion(tmp_path: Path) -> None:
    cortex = ElasticJitJatCortex(db_path=str(tmp_path / "elastic.db"), shm_dir=str(tmp_path / "shm"))
    try:
        cortex.register_faculty(
            FacultyManifest(
                faculty_id="FAC-ELASTIC",
                domain="Core",
                symbol_name="elastic_op",
                category="EXECUTION_KERNEL",
                initial_jat_ratio=25,
            )
        )
        for i in range(15):
            res = cortex.evolve_faculty("FAC-ELASTIC", succeeded=True, learned_wisdom=f"Lesson {i}")
        assert res["new_ratio"] == 10
        assert res["stage"] == "MUSCLE_MEMORY_MASTER"

        re_expanded = cortex.evolve_faculty(
            "FAC-ELASTIC", succeeded=False, new_invariant="Guard against null input"
        )
        assert re_expanded["new_ratio"] == 15
    finally:
        cortex.close()
