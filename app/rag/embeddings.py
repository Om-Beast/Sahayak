"""Embedders: Gemini in production, a hashing embedder for offline mode and tests."""
from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol

import httpx

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"

_STOP = set(
    "a an the and or of to in on for with by at is are was were be been do does did i me my we our you your "
    "it its this that these those can could should would will how what when where which who why if then than "
    "there here from as about into any all have has had not no yes please tell get".split()
)


def _stem(w: str) -> str:
    for suf in ("ing", "ies", "es", "ed", "s"):
        if len(w) > 4 and w.endswith(suf):
            return w[: -len(suf)] + ("y" if suf == "ies" else "")
    return w


def tokens(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return [_stem(w) for w in words if w not in _STOP]


class Embedder(Protocol):
    name: str
    dim: int

    async def embed(self, texts: list[str], *, is_query: bool) -> list[list[float]]: ...


class HashingEmbedder:
    """Deterministic bag-of-words embedding (unigrams + bigrams, signed feature hashing).

    No network, no model download. Good enough for keyword-heavy policy questions and
    makes the whole stack runnable and testable without an API key.
    """

    def __init__(self, dim: int = 768):
        self.dim = dim
        self.name = f"hash-v1-{dim}"

    def _vec(self, text: str) -> list[float]:
        toks = tokens(text)
        feats = toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:])]
        v = [0.0] * self.dim
        for f in feats:
            h = int.from_bytes(hashlib.blake2b(f.encode(), digest_size=8).digest(), "big")
            v[h % self.dim] += 1.0 if (h >> 63) & 1 else -1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    async def embed(self, texts: list[str], *, is_query: bool) -> list[list[float]]:
        return [self._vec(t) for t in texts]


class GeminiEmbedder:
    def __init__(self, api_key: str, model: str, dim: int, client: httpx.AsyncClient):
        self.api_key, self.model, self.dim, self.client = api_key, model, dim, client
        self.name = f"gemini-{model}-{dim}"

    async def embed(self, texts: list[str], *, is_query: bool) -> list[list[float]]:
        task = "RETRIEVAL_QUERY" if is_query else "RETRIEVAL_DOCUMENT"
        out: list[list[float]] = []
        for i in range(0, len(texts), 50):
            batch = texts[i : i + 50]
            body = {
                "requests": [
                    {
                        "model": f"models/{self.model}",
                        "content": {"parts": [{"text": t}]},
                        "taskType": task,
                        "outputDimensionality": self.dim,
                    }
                    for t in batch
                ]
            }
            r = await self.client.post(
                f"{GEMINI_BASE}/models/{self.model}:batchEmbedContents",
                headers={"x-goog-api-key": self.api_key},
                json=body,
                timeout=30,
            )
            r.raise_for_status()
            for e in r.json()["embeddings"]:
                v = e["values"]
                # Truncated Gemini embeddings are not unit length; normalise for cosine.
                n = math.sqrt(sum(x * x for x in v)) or 1.0
                out.append([x / n for x in v])
        return out
