"""
Zero-GPU local embedding provider for jitjat-core.
- Prefers `minishlab/potion-retrieval-32M` (MIT, distilled specifically for retrieval), falling back
  to `minishlab/potion-base-8M` and finally deterministic `lexical-hash-256` if offline.
"""
import hashlib
import re
from typing import Sequence

TOKEN_RE = re.compile(r"[a-z0-9_]+")

try:
    import numpy as np
except ImportError as exc:
    raise RuntimeError("jitjat-core requires numpy>=1.24") from exc


class LocalEmbedder:
    def __init__(
        self,
        model_name: str = "minishlab/potion-retrieval-32M",
        fallback_models: tuple[str, ...] = ("minishlab/potion-base-8M",),
        allow_download: bool = True,
        dim_fallback: int = 256,
    ):
        self.model_name = model_name
        self.dim_fallback = dim_fallback
        self._m2v = None
        self.backend = f"lexical-hash-{dim_fallback}"
        self.dim = dim_fallback

        if allow_download:
            try:
                from model2vec import StaticModel
                for candidate in (model_name,) + tuple(fallback_models):
                    try:
                        self._m2v = StaticModel.from_pretrained(candidate)
                        probe = self._m2v.encode(["probe"])
                        self.dim = int(probe.shape[-1])
                        self.backend = f"model2vec:{candidate}"
                        self.model_name = candidate
                        break
                    except Exception:
                        self._m2v = None
            except Exception:
                self._m2v = None

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        if self._m2v is not None:
            mat = np.asarray(self._m2v.encode(list(texts)), dtype=np.float32)
            norms = np.linalg.norm(mat, axis=1, keepdims=True) + 1e-8
            return mat / norms
        return self._hash_encode(texts)

    def _hash_encode(self, texts: Sequence[str]) -> np.ndarray:
        mat = np.zeros((len(texts), self.dim_fallback), dtype=np.float32)
        for row_i, txt in enumerate(texts):
            low = txt.lower()
            feats = TOKEN_RE.findall(low)
            grams = list(feats)
            for w in feats:
                tg = f"#{w}#"
                if len(tg) >= 4:
                    grams.extend(tg[j:j + 3] for j in range(len(tg) - 2))
            for g in grams:
                h = int.from_bytes(hashlib.blake2b(g.encode("utf-8"), digest_size=4).digest(), "little")
                idx = h % self.dim_fallback
                sign = 1.0 if ((h >> 8) & 1) == 0 else -1.0
                mat[row_i, idx] += sign
            n = float(np.linalg.norm(mat[row_i]))
            if n > 0:
                mat[row_i] /= n
        return mat
