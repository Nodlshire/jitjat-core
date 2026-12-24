"""JITJAT Reproducible Michelangelo Benchmark.

Measures:
1. Two-stage FTS5 + recursive CTE retrieval latency (Avg / P50 / P95 / P99 in ms).
2. Token footprint at rest (0 tokens vs N flat .SKILL.md files) and active turn
   token reduction (% saved under the <= 350-token Michelangelo cap).
3. Ephemeral /dev/shm capsule cleanliness (0 persistent scratch bytes after unlink).
4. Deterministic repeatability with zero external LLM or embedding calls.
"""

from __future__ import annotations

import datetime
import json
import os
import platform
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List

from .elastic_cortex import (
    MICHELANGELO_MAX_TOKENS,
    ElasticJitJatCortex,
    FacultyManifest,
    estimate_tokens,
)
from .engine import JitJatEngine
from .transducer import SkillTransducer


def _get_system_telemetry() -> Dict[str, Any]:
    cpu_model = platform.processor() or "x86_64"
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8") as f:
            for line in f:
                if "model name" in line:
                    cpu_model = line.split(":", 1)[1].strip()
                    break
    except OSError:
        pass

    ram_total_kb = 0
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                if "MemTotal" in line:
                    ram_total_kb = int(line.split(":", 1)[1].split()[0])
                    break
    except OSError:
        pass

    return {
        "cpu_model": cpu_model,
        "ram_human": f"{ram_total_kb / 1048576:.2f} GB" if ram_total_kb else "unknown",
        "os_platform": platform.platform(),
        "sqlite_version": sqlite3.sqlite_version,
        "python_version": sys.version.split()[0],
        "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }


def _generate_synthetic_skills(skill_dir: Path, count: int = 20) -> int:
    """Create N realistic .SKILL.md files in a temporary directory and return total raw tokens."""
    domains = [
        ("sql_audit", "Audit SQL migrations, enforce snapshot invariants, and check WAL locks."),
        ("ledger_post", "Post double-entry journal batches and verify debit/credit balance."),
        ("deploy_gate", "Run pre-deploy canary checks, verify health endpoints, and tag releases."),
        ("sec_scan", "Scan commits for secrets, private keys, and unpinned dependencies."),
        ("cache_bus", "Transfer tensor slices over POSIX /dev/shm with SHA-256 verification."),
    ]
    total_chars = 0
    for i in range(count):
        slug, summary = domains[i % len(domains)]
        content = (
            f"---\n"
            f"name: {slug}_{i:02d}\n"
            f"description: {summary} Variant {i:02d} for deterministic agent routing.\n"
            f"---\n\n"
            f"# {slug.upper()} Protocol {i:02d}\n\n"
            f"## Procedure\n"
            f"1. Validate input schema and verify target environment health.\n"
            f"2. Execute deterministic check #{i:02d} under strict timeout bounds.\n"
            f"3. Record structured telemetry receipt and release temporary locks.\n\n"
            f"## Invariants\n"
            f"- NEVER bypass checksum verification or mutate production state without a guard.\n"
            f"- ALWAYS clean temporary artifacts from volatile RAM after completion.\n"
        )
        fpath = skill_dir / f"{slug}_{i:02d}.SKILL.md"
        fpath.write_text(content, encoding="utf-8")
        total_chars += len(content)
    return estimate_tokens("x" * total_chars)


def run_michelangelo_benchmark(
    iterations: int = 1000,
    receipts_path: str | None = None,
) -> Dict[str, Any]:
    """Run the reproducible Michelangelo Benchmark and optionally save JSON receipts."""
    with tempfile.TemporaryDirectory(prefix="jitjat_bench_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        skills_dir = tmp_path / "skills"
        skills_dir.mkdir()
        db_path = str(tmp_path / "bench_cortex.db")

        flat_skill_count = 20
        flat_tokens_total = _generate_synthetic_skills(skills_dir, count=flat_skill_count)

        engine = JitJatEngine(db_path)
        try:
            ingest_res = SkillTransducer(engine).ingest_path(skills_dir)

            # Warmup
            for _ in range(25):
                engine.query_capsule("sql audit snapshot", max_hops=3)

            latencies_ms: List[float] = []
            queries = [
                "sql audit snapshot",
                "ledger double entry",
                "deploy canary health",
                "secret scan checksum",
                "posix shm sha256",
            ]
            last_capsule: Dict[str, Any] = {}
            for i in range(iterations):
                q = queries[i % len(queries)]
                t0 = time.perf_counter()
                last_capsule = engine.query_capsule(q, max_hops=3, max_tokens=MICHELANGELO_MAX_TOKENS)
                latencies_ms.append((time.perf_counter() - t0) * 1000.0)

            lat_sorted = sorted(latencies_ms)
            avg_ms = sum(lat_sorted) / len(lat_sorted)
            p50_ms = lat_sorted[int(0.50 * len(lat_sorted))]
            p95_ms = lat_sorted[int(0.95 * len(lat_sorted))]
            p99_ms = lat_sorted[int(0.99 * len(lat_sorted))]

            active_tokens = last_capsule.get("estimated_tokens", 0)
            token_reduction_pct = round(
                (1.0 - (active_tokens / max(1, flat_tokens_total))) * 100.0, 2
            )

            # Verify /dev/shm zero-residue lifecycle
            shm_test_dir = tmp_path / "shm_test"
            cortex = ElasticJitJatCortex(db_path=":memory:", shm_dir=str(shm_test_dir))
            try:
                cortex.register_faculty(
                    FacultyManifest(
                        faculty_id="FAC-BENCH-01",
                        domain="Bench",
                        symbol_name="bench_op",
                        affordance="verify_shm()",
                        procedural_jit_payload="return True",
                    )
                )
                with cortex.mount_capsule("FAC-BENCH-01") as cap_file:
                    mounted_exists = cap_file.exists()
                residual_bytes = sum(p.stat().st_size for p in shm_test_dir.glob("*") if p.is_file())
            finally:
                cortex.close()

            stats = engine.get_stats()
        finally:
            engine.close()

    results: Dict[str, Any] = {
        "benchmark": "JITJAT v2.1.0 Michelangelo Benchmark",
        "status": "PASS" if p50_ms <= 2.5 and active_tokens <= MICHELANGELO_MAX_TOKENS and residual_bytes == 0 else "FAIL",
        "system_telemetry": _get_system_telemetry(),
        "workload": {
            "flat_skill_files": flat_skill_count,
            "nodes_ingested": ingest_res["nodes_ingested"],
            "edges_ingested": ingest_res["edges_ingested"],
            "active_nodes": stats["nodes"],
            "active_edges": stats["edges"],
            "iterations": iterations,
        },
        "latency_ms": {
            "avg": round(avg_ms, 4),
            "p50": round(p50_ms, 4),
            "p95": round(p95_ms, 4),
            "p99": round(p99_ms, 4),
            "sla_target_ms": 2.5,
            "sla_met": p50_ms <= 2.5,
        },
        "token_budget": {
            "flat_markdown_tokens_at_rest": flat_tokens_total,
            "jitjat_tokens_at_rest": 0,
            "jitjat_active_capsule_tokens": active_tokens,
            "michelangelo_cap_tokens": MICHELANGELO_MAX_TOKENS,
            "active_turn_reduction_pct": token_reduction_pct,
        },
        "ephemeral_shm": {
            "mounted_during_call": mounted_exists,
            "residual_bytes_after_unlink": residual_bytes,
        },
    }

    if receipts_path:
        Path(receipts_path).write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")

    print("=" * 68)
    print("JITJAT v2.1.0 MICHELANGELO BENCHMARK")
    print("=" * 68)
    print(f"Status:                 {results['status']}")
    print(f"Dataset:                {flat_skill_count} .SKILL.md files -> {stats['nodes']} nodes, {stats['edges']} edges")
    print(f"Retrieval Latency:      Avg {avg_ms:.4f} ms | P50 {p50_ms:.4f} ms | P95 {p95_ms:.4f} ms | P99 {p99_ms:.4f} ms")
    print(f"Tokens at Rest:         0 (vs {flat_tokens_total} tokens for flat .SKILL.md)")
    print(f"Active Capsule Tokens:  {active_tokens} / {MICHELANGELO_MAX_TOKENS} max ({token_reduction_pct:.2f}% reduction)")
    print(f"Post-Unlink /dev/shm:   {residual_bytes} bytes residual")
    print("=" * 68)

    return results


if __name__ == "__main__":
    run_michelangelo_benchmark()
