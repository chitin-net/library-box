"""Embedders. Index and query MUST use the same model (I5)."""
from __future__ import annotations

import hashlib
import math
from typing import Protocol

from librarybox import PINNED_EMBED_MODEL

# e5 family requires these prefixes. HashEmbedder applies them too so a later
# swap to the real model cannot silently desync index vs query.
PASSAGE_PREFIX = "passage: "
QUERY_PREFIX = "query: "
E5_DIM = 384


class Embedder(Protocol):
    name: str
    dim: int

    def embed_passages(self, texts: list[str]) -> list[list[float]]: ...
    def embed_queries(self, texts: list[str]) -> list[list[float]]: ...


def _l2(vec: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / n for x in vec]


class HashEmbedder:
    """Deterministic 384-d bag-of-tokens embedder for tests and dry-runs.

    Not a substitute for multilingual-e5-small in a real index. Same prefix
    convention as E5 so the retriever path is identical.
    """

    name = "hash-e5-standin"
    dim = E5_DIM

    def _token_vec(self, tok: str) -> list[float]:
        # Expand a token into a full-width vector. Repeating a 32-byte digest
        # made unrelated queries look similar and broke I2 (empty retrieval).
        acc: list[float] = []
        n = 0
        while len(acc) < self.dim:
            digest = hashlib.sha256(f"{tok}:{n}".encode("utf-8")).digest()
            for b in digest:
                acc.append((b - 127.5) / 128.0)
                if len(acc) == self.dim:
                    break
            n += 1
        return acc

    def _embed(self, texts: list[str], prefix: str) -> list[list[float]]:
        out: list[list[float]] = []
        for raw in texts:
            acc = [0.0] * self.dim
            for tok in (prefix + (raw or "")).lower().split():
                vec = self._token_vec(tok)
                for i, x in enumerate(vec):
                    acc[i] += x
            out.append(_l2(acc))
        return out

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        return self._embed(texts, PASSAGE_PREFIX)

    def embed_queries(self, texts: list[str]) -> list[list[float]]:
        return self._embed(texts, QUERY_PREFIX)


class E5Embedder:
    """intfloat/multilingual-e5-small via sentence-transformers. Optional extra."""

    name = PINNED_EMBED_MODEL
    dim = E5_DIM

    def __init__(self, model_name: str = PINNED_EMBED_MODEL):
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as e:
            raise RuntimeError(
                "sentence-transformers is required for a real e5 index. "
                "Install requirements-index.txt, or pass --embedder hash for a dry-run."
            ) from e
        self._model = SentenceTransformer(model_name)

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        return self._encode([PASSAGE_PREFIX + t for t in texts])

    def embed_queries(self, texts: list[str]) -> list[list[float]]:
        return self._encode([QUERY_PREFIX + t for t in texts])

    def _encode(self, texts: list[str]) -> list[list[float]]:
        vecs = self._model.encode(texts, normalize_embeddings=True)
        return [v.tolist() for v in vecs]


def load_embedder(kind: str = "hash") -> Embedder:
    if kind in ("hash", "mock"):
        return HashEmbedder()
    if kind in ("e5", PINNED_EMBED_MODEL, "multilingual-e5-small"):
        return E5Embedder()
    raise ValueError(f"unknown embedder {kind!r} (hash|e5)")


class OnDemandEmbedder:
    """Loads the real embedder per call and releases it (I14, `tier-4g`).

    On a constrained tier the embedder is the difference between answering and
    OOMing: multilingual-e5-small plus torch is a large resident cost for a
    box that embeds one short query at a time. This wrapper trades latency for
    footprint — the model is constructed, used, and dropped, so between queries
    the memory is back.

    It is a *posture*, not a default. `tier-8g` and above keep the embedder
    resident because the reload cost dominates there and the memory is
    available. Nothing in this class decides which applies; the tier does.

    `name`/`dim` must be answerable WITHOUT loading, because the I5 collection
    check compares embedder names at startup and must not pay the load cost.
    """

    def __init__(self, kind: str = "e5", name: str = PINNED_EMBED_MODEL,
                 dim: int = E5_DIM):
        self._kind = kind
        self.name = name
        self.dim = dim
        self.loads = 0            # observable, so a test can prove release

    def _with_model(self, fn, texts):
        import gc

        inner = load_embedder(self._kind)
        self.loads += 1
        try:
            return fn(inner, texts)
        finally:
            del inner
            gc.collect()

    def embed_passages(self, texts: list) -> list:
        return self._with_model(lambda m, t: m.embed_passages(t), texts)

    def embed_queries(self, texts: list) -> list:
        return self._with_model(lambda m, t: m.embed_queries(t), texts)
