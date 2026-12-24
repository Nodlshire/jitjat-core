"""JITJAT Optional NumPy QUBO / PLdSB Capsule Packer.

Cleanly ports the Heated-dSB type-aware QUBO capsule packer from Elu
(`jitjat_quantum_v3.py`) with an optional Phase-Leading Discrete Simulated
Bifurcation (PLdSB) step:

    x_tilde_k = x_k + tau_lead * y_k

Enforces:
- Strict <= 350-token (<= 1,400-char) Michelangelo ceiling (accounting for
  formatted `[FORBIDDEN: ...]` / `[TYPE:...]` capsule line wrappers).
- Type-aware priority ordering (polarity=-1 / INHIBITS / INVARIANT pinned first,
  then FACULTY and TOOL, suppressing redundant LOG spam).
- Semantic/lexical duplicate suppression with cached token sets & BoW vectors.
- Graceful automatic fallback to a pure-stdlib greedy packer when NumPy is absent.
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

MICHELANGELO_MAX_TOKENS = 350
MICHELANGELO_MAX_CHARS = 1400

try:
    import numpy as np  # type: ignore

    HAS_NUMPY = True
except ImportError:  # pragma: no cover - exercised via monkeypatch in tests
    np = None  # type: ignore
    HAS_NUMPY = False

TYPE_PRIORITY: Dict[str, int] = {
    "INHIBITS": 0,
    "INVARIANT": 1,
    "FACULTY": 2,
    "TOOL": 3,
    "TEST_GATE": 4,
    "SPEC": 5,
    "POLICY": 6,
    "HEURISTIC": 7,
    "CONCEPT": 8,
    "LOG": 9,
}

_TOKEN_RE = re.compile(r"[a-z0-9_]+")


def format_capsule_line(node: Dict[str, Any]) -> str:
    """Format a node dict identically to ``JitJatEngine.query_capsule``."""
    if int(node.get("polarity", 1)) == -1 or node.get("node_type") == "INHIBITS":
        return f"[FORBIDDEN: {node.get('canonical_symbol', '')}] {node.get('spec_text', '')}"
    return f"[{node.get('node_type', 'CONCEPT')}:{node.get('canonical_symbol', '')}] {node.get('spec_text', '')}"


def _stable_bow_vector(text: str, dim: int = 64) -> List[float]:
    """Compute a single process-stable FNV-1a hashed bag-of-words unit vector."""
    vec = [0.0] * dim
    for tok in _TOKEN_RE.findall((text or "").lower()):
        h = 2166136261
        for ch in tok.encode("utf-8"):
            h = ((h ^ ch) * 16777619) & 0xFFFFFFFF
        vec[h % dim] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    inv_norm = 1.0 / norm
    return [v * inv_norm for v in vec]


def _stable_bow_vectors(
    texts: Sequence[str],
    dim: int = 64,
    ids: Optional[Sequence[str]] = None,
    cache: Optional[Dict[str, List[float]]] = None,
) -> List[List[float]]:
    """Process-stable hashed bag-of-words vectors with optional per-node caching."""
    vecs: List[List[float]] = []
    for i, text in enumerate(texts):
        cache_key = ids[i] if (ids is not None and cache is not None) else None
        if cache_key is not None and cache_key in cache:  # type: ignore[operator]
            vecs.append(cache[cache_key])  # type: ignore[index]
            continue
        vec = _stable_bow_vector(text, dim=dim)
        if cache_key is not None:
            cache[cache_key] = vec  # type: ignore[index]
        vecs.append(vec)
    return vecs


def _jaccard_similarity(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter == 0:
        return 0.0
    return inter / float(len(a) + len(b) - inter)


def _greedy_fallback_pack(
    rel_scores: Sequence[float],
    cand_tokens: Sequence[float],
    cand_ids: Sequence[str],
    node_types: Sequence[str],
    polarities: Sequence[float],
    cand_texts: Optional[Sequence[str]] = None,
    budget: float = float(MICHELANGELO_MAX_TOKENS),
    dup_threshold: float = 0.65,
    token_sets_cache: Optional[Dict[str, set[str]]] = None,
) -> Dict[str, Any]:
    """Pure-stdlib greedy packer with polarity=-1 pinning and cached duplicate suppression."""
    k = len(cand_ids)
    if k == 0:
        return {
            "selected_ids": [],
            "selected_indices": [],
            "tokens": 0.0,
            "packer": "greedy",
        }

    eff_budget = min(float(budget), float(MICHELANGELO_MAX_TOKENS))
    token_sets: List[set[str]] = []
    for i in range(k):
        cid = cand_ids[i]
        if token_sets_cache is not None and cid in token_sets_cache:
            token_sets.append(token_sets_cache[cid])
        else:
            raw = cand_texts[i] if cand_texts is not None else cid
            tset = set(_TOKEN_RE.findall(raw.lower()))
            if token_sets_cache is not None:
                token_sets_cache[cid] = tset
            token_sets.append(tset)

    # Sort pinned inhibitory/invariant nodes first, then by type priority & relevance.
    order = sorted(
        range(k),
        key=lambda i: (
            0 if polarities[i] < 0 or node_types[i] == "INHIBITS" else 1,
            TYPE_PRIORITY.get(node_types[i], 10),
            -float(rel_scores[i]),
            cand_ids[i],
        ),
    )

    chosen: List[int] = []
    used_tokens = 0.0
    for i in order:
        tok = float(cand_tokens[i])
        if used_tokens + tok > eff_budget:
            continue
        is_pinned = polarities[i] < 0 or node_types[i] in ("INHIBITS", "INVARIANT")
        if not is_pinned and chosen:
            is_dup = False
            t_i = token_sets[i]
            nt_i = node_types[i]
            for j in chosen:
                if nt_i == node_types[j] and _jaccard_similarity(t_i, token_sets[j]) >= dup_threshold:
                    is_dup = True
                    break
            if is_dup:
                continue
        chosen.append(i)
        used_tokens += tok

    return {
        "selected_ids": [cand_ids[i] for i in chosen],
        "selected_indices": chosen,
        "tokens": round(used_tokens, 1),
        "packer": "greedy",
    }


def pack_capsule_type_aware_qubo(
    rel_scores: Sequence[float],
    cand_vecs: Optional[Any],
    cand_tokens: Sequence[float],
    cand_ids: Sequence[str],
    node_types: Sequence[str],
    polarities: Optional[Sequence[float]] = None,
    budget: float = float(MICHELANGELO_MAX_TOKENS),
    tau_lead: float = 0.65,
    cand_texts: Optional[Sequence[str]] = None,
    seed: int = 42,
    force_greedy: bool = False,
    token_sets_cache: Optional[Dict[str, set[str]]] = None,
    bow_vecs_cache: Optional[Dict[str, List[float]]] = None,
) -> Dict[str, Any]:
    """Pack candidates into a <=350-token capsule using Heated-dSB QUBO + optional PLdSB."""
    k = len(cand_ids)
    eff_budget = min(float(budget), float(MICHELANGELO_MAX_TOKENS))
    pol_list = [1.0] * k if polarities is None else [float(p) for p in polarities]

    if k == 0:
        return {
            "selected_ids": [],
            "selected_indices": [],
            "tokens": 0.0,
            "packer": "qubo-pldsb" if (HAS_NUMPY and not force_greedy and tau_lead > 0) else ("qubo" if (HAS_NUMPY and not force_greedy) else "greedy"),
        }

    if force_greedy or not HAS_NUMPY:
        return _greedy_fallback_pack(
            rel_scores=rel_scores,
            cand_tokens=cand_tokens,
            cand_ids=cand_ids,
            node_types=node_types,
            polarities=pol_list,
            cand_texts=cand_texts,
            budget=eff_budget,
            token_sets_cache=token_sets_cache,
        )

    rs = np.asarray(rel_scores, dtype=np.float32)
    r_std = float(rs.std())
    r_norm = (rs - rs.mean()) / (r_std + 1e-5)
    pols = np.asarray(pol_list, dtype=np.float32)

    inh_boost = np.where(pols < 0, 3.2, 0.0).astype(np.float32)
    role_boost = np.array(
        [
            1.4
            if nt == "INHIBITS"
            else (
                0.9
                if nt == "INVARIANT"
                else (
                    0.65
                    if nt in ("FACULTY", "TOOL")
                    else (-0.8 if nt == "LOG" else 0.45)
                )
            )
            for nt in node_types
        ],
        dtype=np.float32,
    )
    r_eff = r_norm + inh_boost + role_boost

    if cand_vecs is None:
        source_texts = list(cand_texts) if cand_texts is not None else list(cand_ids)
        vecs = np.asarray(
            _stable_bow_vectors(source_texts, ids=cand_ids, cache=bow_vecs_cache),
            dtype=np.float32,
        )
    else:
        vecs = np.asarray(cand_vecs, dtype=np.float32)

    cn = vecs / (np.linalg.norm(vecs, axis=1, keepdims=True) + 1e-8)
    sub_s = (cn @ cn.T).astype(np.float32)
    np.fill_diagonal(sub_s, 0.0)

    t_arr = np.array(node_types)
    same_type = t_arr[:, None] == t_arr[None, :]
    np.fill_diagonal(same_type, False)

    is_core = np.array(
        [nt in ("INHIBITS", "INVARIANT", "FACULTY", "TOOL") for nt in node_types],
        dtype=bool,
    )
    diff_core = (~same_type) & (is_core[:, None] & is_core[None, :])
    np.fill_diagonal(diff_core, False)

    same_repel = np.where(same_type, np.maximum(sub_s - 0.65, 0.0) / 0.35, 0.0).astype(np.float32)
    comp_attract = np.where(diff_core, 1.0, 0.0).astype(np.float32)

    sub_t = np.asarray(cand_tokens, dtype=np.float32)
    q_mat = 14.0 * same_repel - 2.0 * comp_attract
    np.fill_diagonal(q_mat, 0.0)
    lin = -2.6 * r_eff + 0.012 * sub_t

    j_mat = -0.5 * q_mat
    h_vec = -0.5 * (q_mat.sum(axis=1) + lin)
    c0 = 0.5 / (math.sqrt(k) * (float(j_mat.std()) + 1e-5))

    rng = np.random.default_rng(seed)
    x = (rng.random((12, k), dtype=np.float32) - 0.5) * 0.1
    y = np.zeros_like(x)
    dt = 0.45
    tau = float(max(0.0, tau_lead))

    for st in range(24):
        a = st / 24.0
        # Phase-Leading Discrete Simulated Bifurcation (PLdSB): x_tilde_k = x_k + tau * y_k
        x_lead = x + tau * y
        q_sign = np.sign(np.where(x_lead == 0.0, 1.0, x_lead))
        noise = 0.14 * (1.0 - a) * rng.standard_normal(y.shape, dtype=np.float32)
        y = y + (-(1.0 - a) * x + c0 * (q_sign @ j_mat + h_vec)) * dt + noise
        x_next = x + y * dt
        hit = np.abs(x_next) > 1.0
        x = np.clip(x_next, -1.0, 1.0)
        y = np.where(hit, 0.0, y)

    bx = (x > 0).astype(np.float32)
    toks = bx @ sub_t
    en = np.einsum("ai,ij,aj->a", bx, q_mat, bx) + bx @ lin
    sel = bx[int(np.argmin(np.where(toks <= eff_budget, en, 1e9)))].copy()
    if float(sel @ sub_t) > eff_budget:
        sel[:] = 0.0

    # Ensure pinned polarity=-1 / INHIBITS / INVARIANT items are included if they fit.
    pinned_indices = [
        i for i in range(k)
        if pols[i] < 0 or node_types[i] in ("INHIBITS", "INVARIANT")
    ]
    pinned_indices.sort(
        key=lambda i: (0 if pols[i] < 0 else 1, TYPE_PRIORITY.get(node_types[i], 10), -float(r_eff[i]))
    )
    for pi in pinned_indices:
        if sel[pi] < 0.5 and float(sel @ sub_t) + float(sub_t[pi]) <= eff_budget:
            sel[pi] = 1.0

    for _ in range(14):
        rem = eff_budget - float(sel @ sub_t)
        valid = (sel < 0.5) & (sub_t <= rem)
        if not valid.any():
            break
        mg = 2.6 * r_eff - 0.012 * sub_t - 2.0 * (q_mat @ sel)
        scores = np.where(valid, mg, -1e9)
        bi = int(np.argmax(scores))
        min_gain = 0.60 if node_types[bi] == "LOG" else 0.25
        if scores[bi] <= min_gain:
            break
        sel[bi] = 1.0

    chosen = [i for i in range(k) if sel[i] > 0.5]
    chosen.sort(
        key=lambda i: (
            0 if pols[i] < 0 or node_types[i] == "INHIBITS" else 1,
            TYPE_PRIORITY.get(node_types[i], 10),
            -float(r_eff[i]),
            cand_ids[i],
        )
    )
    return {
        "selected_ids": [cand_ids[i] for i in chosen],
        "selected_indices": chosen,
        "tokens": round(float(sum(sub_t[i] for i in chosen)), 1),
        "packer": "qubo-pldsb" if tau > 0.0 else "qubo",
    }


def pack_nodes_for_capsule(
    nodes: Sequence[Dict[str, Any]],
    max_tokens: int = MICHELANGELO_MAX_TOKENS,
    use_qubo: bool = False,
    tau_lead: float = 0.65,
    token_sets_cache: Optional[Dict[str, set[str]]] = None,
    bow_vecs_cache: Optional[Dict[str, List[float]]] = None,
) -> Tuple[List[Dict[str, Any]], str]:
    """Pack node dicts using exact formatted wrapper lengths (`[FORBIDDEN: ...]` / `[TYPE:...]`)."""
    if not nodes:
        return [], ("qubo-pldsb" if (use_qubo and HAS_NUMPY and tau_lead > 0) else "greedy")

    cand_ids = [str(n["node_id"]) for n in nodes]
    node_types = [str(n.get("node_type", "CONCEPT")) for n in nodes]
    polarities = [float(n.get("polarity", 1)) for n in nodes]
    formatted_lines = [format_capsule_line(n) for n in nodes]
    # Include newline separator cost (1 char) conservatively in token estimate.
    cand_tokens = [float(max(1, (len(line) + 4) // 4)) for line in formatted_lines]
    rel_scores = [float(n.get("effective_score", n.get("priority_weight", 0.5))) for n in nodes]

    result = pack_capsule_type_aware_qubo(
        rel_scores=rel_scores,
        cand_vecs=None,
        cand_tokens=cand_tokens,
        cand_ids=cand_ids,
        node_types=node_types,
        polarities=polarities,
        budget=float(min(max_tokens, MICHELANGELO_MAX_TOKENS)),
        tau_lead=tau_lead,
        cand_texts=formatted_lines,
        force_greedy=not use_qubo,
        token_sets_cache=token_sets_cache,
        bow_vecs_cache=bow_vecs_cache,
    )
    selected = [nodes[i] for i in result["selected_indices"]]
    return selected, str(result["packer"])
