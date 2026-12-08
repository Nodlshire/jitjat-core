"""JITJAT Bounded Plasticity Engine (The 4 Mathematical Plasticity Laws).

1. Fault Bifurcation: ERR_ENV_TRANSIENT applies zero LTD and leaves weights invariant.
2. Bounded Bayesian-Oja Normalization: w = (2.0 + S) / (4.0 + S + 3.5 * F) in [0.0, 1.0].
3. Inhibitory Synapse Inversion: creates/activates an INHIBITS guardrail node when
   consecutive_failures >= 3 and w < 0.15, flipping polarity to -1.
4. Exponential Elastic JAT Contraction: 1.0 + 24.0 * exp(-ltp / 250000.0) with macro
   promotion at success_count >= 5 and ltp >= 250000.
"""

from __future__ import annotations

import hashlib
import math
import re
import sqlite3
import time
import uuid
from typing import Any, Dict, List

from .bootstrap import configure_connection, init_substrate_schema

VALID_OUTCOME_CLASSES = frozenset({
    "VERIFIED_PASS",
    "ERR_ENV_TRANSIENT",
    "ERR_LOGIC_ASSERT",
})


def compute_bayesian_oja_weight(success_count: int, failure_count: int) -> float:
    """Law 2: Bounded Bayesian-Oja weight with gamma=3.5 asymmetric falsification penalty."""
    s = max(0, int(success_count))
    f = max(0, int(failure_count))
    w = (2.0 + s) / (4.0 + s + 3.5 * f)
    return round(max(0.0, min(1.0, w)), 6)


def compute_elastic_jat_budget(ltp_micro_units: int) -> float:
    """Law 4: Exponential JAT contraction from 25.0% down toward 1.0%."""
    ltp = max(0, int(ltp_micro_units))
    return round(1.0 + (24.0 * math.exp(-ltp / 250000.0)), 4)


def _sanitize_key(pathway_key: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", pathway_key).strip("_")[:64] or "PATHWAY"


def record_outcome(
    db_path: str,
    pathway_key: str,
    outcome_class: str,
    reason: str = "",
) -> Dict[str, Any]:
    """Record an execution outcome and apply all 4 Bounded Plasticity Laws atomically."""
    init_substrate_schema(db_path)
    oclass = (outcome_class or "VERIFIED_PASS").strip().upper()
    if oclass not in VALID_OUTCOME_CLASSES:
        raise ValueError(f"Unsupported outcome_class: {outcome_class}")

    pkey = pathway_key.strip()[:160]
    if not pkey:
        raise ValueError("pathway_key cannot be empty")

    now_ts = int(time.time())
    conn = sqlite3.connect(db_path, timeout=30.0)
    try:
        configure_connection(conn)
        row = conn.execute(
            """
            SELECT success_count, failure_count, consecutive_failures, ltp_micro_units,
                   weight_w, polarity, jat_budget_pct, macro_compiled
            FROM pathway_plasticity_state
            WHERE pathway_key = ?;
            """,
            (pkey,),
        ).fetchone()

        if row:
            s_cnt, f_cnt, consec_f, ltp, w_before, polarity, jat_pct, macro_flag = tuple(row)
        else:
            s_cnt, f_cnt, consec_f, ltp, w_before, polarity, jat_pct, macro_flag = (
                0,
                0,
                0,
                0,
                0.5,
                1,
                25.0,
                0,
            )

        delta_ltp = 0
        inhibited_now = False

        if oclass == "ERR_ENV_TRANSIENT":
            # Law 1: Environmental faults leave synaptic weights and counts invariant.
            w_after = float(w_before)
        elif oclass == "VERIFIED_PASS":
            s_cnt += 1
            consec_f = 0
            delta_ltp = 50000
            ltp += delta_ltp
            w_after = compute_bayesian_oja_weight(s_cnt, f_cnt)
            if w_after >= 0.15:
                polarity = 1
            jat_pct = compute_elastic_jat_budget(ltp)
            if s_cnt >= 5 and ltp >= 250000:
                macro_flag = 1
        else:
            # ERR_LOGIC_ASSERT
            f_cnt += 1
            consec_f += 1
            delta_ltp = -50000
            w_after = compute_bayesian_oja_weight(s_cnt, f_cnt)
            jat_pct = compute_elastic_jat_budget(ltp)
            if consec_f >= 3 and w_after < 0.15:
                polarity = -1
                inhibited_now = True

        conn.execute(
            """
            INSERT INTO pathway_plasticity_state (
                pathway_key, success_count, failure_count, consecutive_failures,
                ltp_micro_units, weight_w, polarity, jat_budget_pct, macro_compiled, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(pathway_key) DO UPDATE SET
                success_count = excluded.success_count,
                failure_count = excluded.failure_count,
                consecutive_failures = excluded.consecutive_failures,
                ltp_micro_units = excluded.ltp_micro_units,
                weight_w = excluded.weight_w,
                polarity = excluded.polarity,
                jat_budget_pct = excluded.jat_budget_pct,
                macro_compiled = excluded.macro_compiled,
                updated_at = excluded.updated_at;
            """,
            (pkey, s_cnt, f_cnt, consec_f, ltp, w_after, polarity, jat_pct, macro_flag, now_ts),
        )

        outcome_id = f"OUT-{uuid.uuid4().hex[:12]}"
        conn.execute(
            """
            INSERT INTO outcome_ledger (
                outcome_id, pathway_key, outcome_class, weight_before,
                weight_after, polarity, delta_ltp, reason, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                outcome_id,
                pkey,
                oclass,
                float(w_before),
                float(w_after),
                int(polarity),
                int(delta_ltp),
                reason[:300],
                now_ts,
            ),
        )

        if inhibited_now:
            node_id = f"INHIBITS-{_sanitize_key(pkey)}"
            spec_text = f"FORBIDDEN PATHWAY: {pkey} ({reason or '3+ consecutive logic failures'})"[:240]
            sha = hashlib.sha256(spec_text.encode("utf-8")).hexdigest()
            conn.execute(
                """
                INSERT INTO synaptic_hypergraph_nodes (
                    node_id, node_type, canonical_symbol, source_path, ast_locator,
                    spec_text, spec_summary, content_sha256, base_jat_pct,
                    ltp_micro_units, status, created_at, updated_at
                ) VALUES (?, 'INHIBITS', ?, 'jitjat/plasticity.py', ?, ?, ?, ?, 1.0, 0, 'ACTIVE', ?, ?)
                ON CONFLICT(node_id) DO UPDATE SET
                    spec_text = excluded.spec_text,
                    spec_summary = excluded.spec_summary,
                    content_sha256 = excluded.content_sha256,
                    status = 'ACTIVE',
                    updated_at = excluded.updated_at;
                """,
                (node_id, f"INHIBITS:{pkey}", f"inhibits:{pkey}", spec_text, spec_text, sha, now_ts, now_ts),
            )
            conn.execute("DELETE FROM synaptic_lexicon_fts WHERE node_id = ?;", (node_id,))
            conn.execute(
                """
                INSERT INTO synaptic_lexicon_fts (
                    node_id, canonical_symbol, surface_aliases, spec_summary
                ) VALUES (?, ?, ?, ?);
                """,
                (node_id, f"INHIBITS:{pkey}", pkey, spec_text),
            )

        conn.commit()
    finally:
        conn.close()

    return {
        "outcome_id": outcome_id,
        "pathway_key": pkey,
        "outcome_class": oclass,
        "weight_before": float(w_before),
        "weight_after": float(w_after),
        "polarity": int(polarity),
        "delta_ltp": int(delta_ltp),
        "jat_budget_pct": float(jat_pct),
        "macro_compiled": int(macro_flag),
        "inhibited": inhibited_now,
    }


def get_forbidden_pathways(db_path: str, limit: int = 10) -> List[str]:
    """Return active INHIBITS guardrail descriptions."""
    conn = sqlite3.connect(db_path, timeout=10.0)
    try:
        rows = conn.execute(
            """
            SELECT spec_text FROM synaptic_hypergraph_nodes
            WHERE node_type = 'INHIBITS' AND status = 'ACTIVE'
            ORDER BY updated_at DESC
            LIMIT ?;
            """,
            (int(limit),),
        ).fetchall()
        return [str(r[0]) for r in rows]
    finally:
        conn.close()
