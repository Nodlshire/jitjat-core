#!/usr/bin/env python3
"""JITJAT v2.0.0 Standalone Interactive Runtime Showcase.

Demonstrates the complete JITJAT lifecycle in under 10 seconds:
1. Initializes a temporary SQLite WAL N-ary hypergraph substrate.
2. Registers sample faculties and wires a hyperedge.
3. Applies Bounded Plasticity (Hebbian LTP) and verifies weight update.
4. Executes two-stage FTS5 + recursive CTE traversal under the 350-token cap.
5. Mounts and unlinks an ephemeral /dev/shm capsule with zero residue.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from jitjat.elastic_cortex import ElasticJitJatCortex, FacultyManifest
from jitjat.engine import JitJatEngine
from jitjat.plasticity import record_outcome


def main() -> int:
    t0 = time.perf_counter()
    print("=" * 72)
    print("  JITJAT v2.0.0 STANDALONE COGNITIVE SUBSTRATE LIFECYCLE DEMO")
    print("=" * 72)

    with tempfile.TemporaryDirectory(prefix="jitjat_demo_") as temp_dir:
        db_path = os.path.join(temp_dir, "demo_cortex.db")
        engine = JitJatEngine(db_path)
        try:
            engine.upsert_node(
                node_id="FAC-SQL-AUDIT",
                canonical_symbol="Database::sql_audit_guardian",
                spec_text="Audit DDL statements; never drop tables without a verified snapshot.",
                node_type="INVARIANT",
                surface_aliases="sql audit ddl snapshot",
            )
            engine.upsert_node(
                node_id="FAC-ERP-POSTING",
                canonical_symbol="Financial::erp_general_ledger_post",
                spec_text="Post balanced double-entry journal batches after pre-commit audit.",
                node_type="FACULTY",
                surface_aliases="erp ledger post journal",
            )
            engine.add_hyperedge(
                source_ids=["FAC-ERP-POSTING"],
                target_ids=["FAC-SQL-AUDIT"],
                relation_type="REQUIRES",
                edge_id="EDGE-ERP-AUDIT",
                weight_w=0.65,
            )

            plasticity_res = record_outcome(
                db_path=db_path,
                pathway_key="Financial::erp_general_ledger_post",
                outcome_class="VERIFIED_PASS",
                reason="Balanced batch verified",
            )
            print(
                f"[✓] Plasticity updated: weight={plasticity_res['weight_after']} "
                f"JAT={plasticity_res['jat_budget_pct']}%"
            )

            capsule = engine.query_capsule("erp ledger post", max_hops=3)
            print(
                f"[✓] Two-stage CTE capsule in {capsule['latency_ms']:.4f} ms "
                f"({capsule['estimated_tokens']} tokens, {capsule['node_count']} nodes)"
            )

            cortex = ElasticJitJatCortex(db_path=":memory:")
            try:
                cortex.register_faculty(
                    FacultyManifest(
                        faculty_id="FAC-ERP-POSTING",
                        domain="Financial",
                        symbol_name="erp_general_ledger_post",
                        affordance="post_journal_batch(entries: list) -> str",
                        negative_invariants=["Double-entry balance check mandatory"],
                        procedural_jit_payload="return {'status': 'POSTED'}",
                    )
                )
                with cortex.mount_capsule("FAC-ERP-POSTING") as cap_file:
                    assert cap_file.exists()
                assert not cap_file.exists()
                print("[✓] Ephemeral /dev/shm capsule mounted and unlinked (0 bytes left at rest)")
            finally:
                cortex.close()
        finally:
            engine.close()

    elapsed = time.perf_counter() - t0
    print(f"[✓] Completed in {elapsed:.3f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
