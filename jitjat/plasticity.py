"""JITJAT Bounded Plasticity Engine (The 4 Mathematical Plasticity Laws).

1. Fault Bifurcation: ERR_ENV_TRANSIENT applies zero LTD and leaves weights invariant.
2. Bounded Bayesian-Oja Normalization: w = (2.0 + S) / (4.0 + S + 3.5 * F) in [0.0, 1.0].
3. Inhibitory Synapse Inversion: creates/activates an INHIBITS guardrail node (and
   wires an INHIBITS hyperedge when a matching pathway node exists) when
   consecutive_failures >= 3 and w < 0.15, flipping polarity to -1. Retires stale
   INHIBITS nodes when the pathway recovers (polarity returns to +1).
4. Exponential Elastic JAT Contraction: 1.0 + 24.0 * exp(-ltp / 250000.0) with macro
   promotion at success_count >= 5 and ltp >= 250000. Decrements ltp_micro_units on
   ERR_LOGIC_ASSERT so JAT budgets re-expand after logic failures.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .bootstrap import configure_connection, init_schema_on_connection

VALID_OUTCOME_CLASSES = frozenset({
    "VERIFIED_PASS",
    "ERR_ENV_TRANSIENT",
    "ERR_LOGIC_ASSERT",
})

_CACHE_LOCK = threading.Lock()
_CONN_CACHE: Dict[str, Tuple[sqlite3.Connection, Optional[int]]] = {}


def _stat_inode(db_path: str) -> Optional[int]:
    if db_path == ":memory:":
        return None
    try:
        return os.stat(db_path).st_ino
    except OSError:
        return None


def _get_cached_connection(db_path: str) -> sqlite3.Connection:
    """Return a persistent WAL connection with one-time schema init per DB file inode."""
    resolved = db_path if db_path == ":memory:" else str(Path(db_path).expanduser().resolve())
    with _CACHE_LOCK:
        cached = _CONN_CACHE.get(resolved)
        cur_ino = _stat_inode(resolved)
        if cached is not None:
            conn, prev_ino = cached
            if resolved == ":memory:" or (cur_ino is not None and cur_ino == prev_ino):
                return conn
            try:
                conn.close()
            except sqlite3.Error:
                pass
            _CONN_CACHE.pop(resolved, None)

        if resolved != ":memory:":
            Path(resolved).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(resolved, timeout=30.0, check_same_thread=False)
        configure_connection(conn)
        init_schema_on_connection(conn)
        _CONN_CACHE[resolved] = (conn, _stat_inode(resolved))
        return conn


def close_cached_connections() -> None:
    """Close all cached plasticity SQLite connections."""
    with _CACHE_LOCK:
        for conn, _ in _CONN_CACHE.values():
            try:
                conn.close()
            except sqlite3.Error:
                pass
        _CONN_CACHE.clear()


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
    oclass = (outcome_class or "VERIFIED_PASS").strip().upper()
    if oclass not in VALID_OUTCOME_CLASSES:
        raise ValueError(f"Unsupported outcome_class: {outcome_class}")

    pkey = pathway_key.strip()[:160]
    if not pkey:
        raise ValueError("pathway_key cannot be empty")

    now_ts = int(time.time())
    conn = _get_cached_connection(db_path)

    with _CACHE_LOCK:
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
            s_cnt, f_cnt, consec_f, ltp, w_before, polarity, jat_pct, macro_flag = (
                int(row[0]), int(row[1]), int(row[2]), int(row[3]),
                float(row[4]), int(row[5]), float(row[6]), int(row[7]),
            )
        else:
            s_cnt, f_cnt, consec_f, ltp, w_before, polarity, jat_pct, macro_flag = (
                0, 0, 0, 0, 0.5, 1, 25.0, 0,
            )

        prev_polarity = polarity
        delta_ltp = 0
        inhibited_now = False
        recovered_now = False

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
                if prev_polarity == -1:
                    recovered_now = True
                polarity = 1
            jat_pct = compute_elastic_jat_budget(ltp)
            if s_cnt >= 5 and ltp >= 250000:
                macro_flag = 1
        else:
            # ERR_LOGIC_ASSERT: decrement LTP so elastic JAT budget re-expands.
            f_cnt += 1
            consec_f += 1
            delta_ltp = -50000
            ltp = max(0, ltp + delta_ltp)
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

        # Keep matching hypergraph node and incident edges synchronized with plasticity state.
        matched_node = conn.execute(
            """
            SELECT node_id FROM synaptic_hypergraph_nodes
            WHERE node_id = ? OR canonical_symbol = ?
            LIMIT 1;
            """,
            (pkey, pkey),
        ).fetchone()
        matched_node_id = str(matched_node[0]) if matched_node else None

        if oclass != "ERR_ENV_TRANSIENT" and matched_node_id is not None:
            conn.execute(
                """
                UPDATE synaptic_hypergraph_edges
                SET weight_w = ?,
                    polarity = ?,
                    ltp_micro_units = ?,
                    success_count = ?,
                    logic_fail_count = ?,
                    jat_elastic_pct = ?,
                    last_activated_at = ?
                WHERE edge_id IN (
                    SELECT edge_id FROM synaptic_incidence
                    WHERE node_id = ? AND incident_role = 'SOURCE_CONJUNCT'
                );
                """,
                (
                    float(w_after),
                    int(polarity),
                    int(ltp),
                    int(s_cnt),
                    int(f_cnt),
                    float(jat_pct),
                    now_ts,
                    matched_node_id,
                ),
            )
            conn.execute(
                """
                UPDATE synaptic_hypergraph_nodes
                SET ltp_micro_units = ?,
                    base_jat_pct = ?,
                    updated_at = ?
                WHERE node_id = ?;
                """,
                (int(ltp), float(jat_pct), now_ts, matched_node_id),
            )

        inh_node_id = f"INHIBITS-{_sanitize_key(pkey)}"
        if inhibited_now:
            spec_text = f"FORBIDDEN PATHWAY: {pkey} ({reason or '3+ consecutive logic failures'})"[:240]
            sha = hashlib.sha256(spec_text.encode("utf-8")).hexdigest()
            conn.execute(
                """
                INSERT INTO synaptic_hypergraph_nodes (
                    node_id, node_type, canonical_symbol, source_path, ast_locator,
                    spec_text, spec_summary, surface_aliases, content_sha256, base_jat_pct,
                    ltp_micro_units, status, created_at, updated_at, decay_half_life_days
                ) VALUES (?, 'INHIBITS', ?, 'jitjat/plasticity.py', ?, ?, ?, ?, ?, 1.0, 0, 'ACTIVE', ?, ?, NULL)
                ON CONFLICT(node_id) DO UPDATE SET
                    spec_text = excluded.spec_text,
                    spec_summary = excluded.spec_summary,
                    surface_aliases = excluded.surface_aliases,
                    content_sha256 = excluded.content_sha256,
                    status = 'ACTIVE',
                    decay_half_life_days = NULL,
                    updated_at = excluded.updated_at;
                """,
                (
                    inh_node_id,
                    f"INHIBITS:{pkey}",
                    f"inhibits:{pkey}",
                    spec_text,
                    spec_text,
                    pkey,
                    sha,
                    now_ts,
                    now_ts,
                ),
            )
            if matched_node_id is not None:
                inh_edge_id = f"EDGE-INH-{_sanitize_key(pkey)}"
                conn.execute(
                    """
                    INSERT INTO synaptic_hypergraph_edges (
                        edge_id, relation_type, guard_predicate_json, polarity,
                        ltp_micro_units, success_count, logic_fail_count, weight_w,
                        jat_elastic_pct, last_activated_at, created_at
                    ) VALUES (?, 'INHIBITS', '{}', -1, 0, 0, ?, ?, 1.0, ?, ?)
                    ON CONFLICT(edge_id) DO UPDATE SET
                        polarity = -1,
                        logic_fail_count = excluded.logic_fail_count,
                        weight_w = excluded.weight_w,
                        last_activated_at = excluded.last_activated_at;
                    """,
                    (inh_edge_id, int(f_cnt), float(w_after), now_ts, now_ts),
                )
                conn.executemany(
                    """
                    INSERT OR IGNORE INTO synaptic_incidence (
                        edge_id, node_id, incident_role, evaluation_order
                    ) VALUES (?, ?, ?, 0);
                    """,
                    [
                        (inh_edge_id, matched_node_id, "SOURCE_CONJUNCT"),
                        (inh_edge_id, inh_node_id, "INHIBITOR_GATE"),
                    ],
                )
        elif recovered_now:
            # Retire stale INHIBITS guardrail node so recovered pathways stop poisoning capsules.
            conn.execute(
                """
                UPDATE synaptic_hypergraph_nodes
                SET status = 'QUARANTINED',
                    updated_at = ?
                WHERE node_id = ? AND node_type = 'INHIBITS';
                """,
                (now_ts, inh_node_id),
            )
            conn.execute(
                """
                UPDATE synaptic_hypergraph_edges
                SET polarity = 1,
                    weight_w = ?,
                    last_activated_at = ?
                WHERE edge_id = ?;
                """,
                (float(w_after), now_ts, f"EDGE-INH-{_sanitize_key(pkey)}"),
            )

        conn.commit()

    return {
        "outcome_id": outcome_id,
        "pathway_key": pkey,
        "outcome_class": oclass,
        "weight_before": float(w_before),
        "weight_after": float(w_after),
        "polarity": int(polarity),
        "delta_ltp": int(delta_ltp),
        "ltp_micro_units": int(ltp),
        "jat_budget_pct": float(jat_pct),
        "macro_compiled": int(macro_flag),
        "inhibited": inhibited_now,
        "recovered": recovered_now,
    }


def get_forbidden_pathways(db_path: str, limit: int = 10) -> List[str]:
    """Return active INHIBITS guardrail descriptions."""
    conn = _get_cached_connection(db_path)
    with _CACHE_LOCK:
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
