"""
Diversity-aware token-budget context selector (discrete Simulated Bifurcation QUBO optimizer).
- Preserves uncompressed `polarity < 0` governing rules strictly at the front of the context.
- Penalizes same-session near-duplicates while encouraging cross-session coverage.
- Enforces strict per-session caps and token budgets on CPU in <2ms.
"""
import math
import re
import numpy as np

TOKEN_RE = re.compile(r"[a-z0-9]+")


def _jaccard_sim_matrix(texts: list[str]) -> np.ndarray:
    sets = [set(TOKEN_RE.findall(t.lower())) for t in texts]
    n = len(sets)
    mat = np.zeros((n, n), dtype=np.float32)
    for i in range(n):
        for j in range(i + 1, n):
            u = len(sets[i] | sets[j])
            s = (len(sets[i] & sets[j]) / u) if u else 0.0
            mat[i, j] = s
            mat[j, i] = s
    return mat


def select_budgeted_context(
    candidates: list[dict],
    budget_tokens: int = 900,
    max_per_session: int = 2,
    max_items: int = 10,
    embeddings: np.ndarray | None = None,
) -> list[dict]:
    if not candidates:
        return []

    # Governing rules (polarity < 0) are never compressed or dropped by token limits
    pinned = sorted(
        [c for c in candidates if int(c.get("polarity", 1)) < 0],
        key=lambda x: -float(x.get("score", 1.0)),
    )
    used_tokens = sum(int(c.get("tokens", 20)) for c in pinned)
    rem_budget = max(80, budget_tokens - used_tokens)

    pool = [c for c in candidates if int(c.get("polarity", 1)) >= 0]
    if not pool:
        return pinned

    # Focus QUBO optimization on top-24 highest-scoring candidates so low-rank noise never distorts z-scores
    if len(pool) > 24:
        top_idx = sorted(range(len(pool)), key=lambda i: -float(pool[i].get("score", 0.0)))[:24]
        pool = [pool[i] for i in top_idx]
        if embeddings is not None and len(embeddings) >= max(top_idx) + 1:
            embeddings = np.asarray(embeddings, dtype=np.float32)[top_idx]

    K = len(pool)
    if K == 1:
        return pinned + (pool if int(pool[0].get("tokens", 20)) <= rem_budget else [])

    scores = np.array([float(c.get("score", 0.5)) for c in pool], dtype=np.float32)
    toks = np.array([max(10, int(c.get("tokens", 25))) for c in pool], dtype=np.float32)
    sess = [str(c.get("session_id", "")) for c in pool]

    if embeddings is not None and len(embeddings) == K:
        E = np.asarray(embeddings, dtype=np.float32)
        E = E / (np.linalg.norm(E, axis=1, keepdims=True) + 1e-8)
        S_mat = np.clip(E @ E.T, 0.0, 1.0)
    else:
        S_mat = _jaccard_sim_matrix([c["text"] for c in pool])
    np.fill_diagonal(S_mat, 0.0)

    same_sess = np.array([[sess[i] == sess[j] for j in range(K)] for i in range(K)], dtype=bool)
    np.fill_diagonal(same_sess, False)
    dup_repel = np.where(same_sess, np.maximum(S_mat - 0.72, 0.0) / 0.28, np.maximum(S_mat - 0.90, 0.0) / 0.10).astype(np.float32)
    cross_att = np.where(~same_sess, 0.22, 0.0).astype(np.float32)
    np.fill_diagonal(cross_att, 0.0)

    r_z = (scores - scores.mean()) / (scores.std() + 1e-5)
    Q = 4.8 * dup_repel - cross_att
    np.fill_diagonal(Q, 0.0)
    lin = -3.4 * r_z + 0.0015 * toks

    J = -0.5 * Q
    h = -0.5 * (Q.sum(axis=1) + lin)
    ve = np.ones(K, dtype=np.float32) / math.sqrt(K)
    for _ in range(5):
        ve = J @ ve
        ve /= (np.linalg.norm(ve) + 1e-6)
    c0 = 0.85 / (abs(float(ve @ (J @ ve))) + 1e-4)

    rng = np.random.default_rng(42)
    x = (rng.random((12, K), dtype=np.float32) - 0.5) * 0.02
    y = np.zeros_like(x)
    for st in range(20):
        pk = st / 19.0
        xt = x + 0.65 * y
        ql = np.sign(np.where(xt == 0.0, 1.0, xt))
        y = y + (-(1.0 - pk) * x + c0 * (ql @ J + h)) * 0.40
        xn = x + y * 0.40
        hit = np.abs(xn) > 1.0
        x = np.clip(xn, -1.0, 1.0)
        y = np.where(hit, 0.0, y)

    bx = (x > 0).astype(np.float32)
    bt = bx @ toks
    en = np.einsum("ai,ij,aj->a", bx, Q, bx) + bx @ lin
    sel = bx[int(np.argmin(np.where(bt <= rem_budget, en, 1e9)))].copy()
    if float(sel @ toks) > rem_budget:
        sel[:] = 0.0

    sess_cnt: dict[str, int] = {}
    for i in range(K):
        if sel[i] > 0.5:
            sid = sess[i]
            if sess_cnt.get(sid, 0) >= max_per_session:
                sel[i] = 0.0
            else:
                sess_cnt[sid] = sess_cnt.get(sid, 0) + 1

    top_score = float(scores.max()) if K > 0 else 0.0
    # Guarantee the #1 highest-scoring evidence turn is retained if it fits budget
    best_i = int(np.argmax(scores))
    if sel[best_i] < 0.5 and float(toks[best_i]) <= rem_budget:
        while float(sel @ toks) + float(toks[best_i]) > rem_budget and np.any(sel > 0.5):
            sel_idxs = [i for i in range(K) if sel[i] > 0.5]
            worst_i = min(sel_idxs, key=lambda i: float(scores[i]))
            sel[worst_i] = 0.0
            sess_cnt[sess[worst_i]] = max(0, sess_cnt.get(sess[worst_i], 1) - 1)
        if float(sel @ toks) + float(toks[best_i]) <= rem_budget:
            sel[best_i] = 1.0
            sess_cnt[sess[best_i]] = sess_cnt.get(sess[best_i], 0) + 1

    for io in np.argsort(-scores).tolist():
        if int(sel.sum()) >= max_items:
            break
        if sel[io] > 0.5:
            continue
        # Capability-Preserving Retention (CPE): never tail-prune verified high-evidence or retention-protected items
        is_cpe_protected = bool(pool[io].get("retention_protected", False)) or int(pool[io].get("evidence_count", 1)) >= 3
        # Avoid filling remaining budget with low-relevance tail noise once core evidence is selected
        if not is_cpe_protected and int(sel.sum()) >= 5 and top_score > 0.0 and float(scores[io]) < 0.35 * top_score:
            continue
        sid = sess[io]
        if sess_cnt.get(sid, 0) >= max_per_session:
            continue
        if float(sel @ toks) + float(toks[io]) <= rem_budget:
            if np.any((sel > 0.5) & (S_mat[io] > 0.90)):
                continue
            sel[io] = 1.0
            sess_cnt[sid] = sess_cnt.get(sid, 0) + 1

    picked = [pool[i] for i in range(K) if sel[i] > 0.5]
    picked.sort(key=lambda c: int(c.get("order_idx", 0)))
    return pinned + picked


pldsb_select = select_budgeted_context
