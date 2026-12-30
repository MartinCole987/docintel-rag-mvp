"""Embedding providers.

* `LocalHashEmbedder`  - zero-dependency, deterministic, offline (feature hashing of
  stemmed unigrams + bigrams). Not semantic, but good lexical retrieval and means every
  feature works with no API key.
* `OpenAIEmbedder` / `GeminiEmbedder` - used automatically when a key is configured.
  Both are asked for `EMBEDDING_DIM` dimensions so the DB column never changes size.
"""
from __future__ import annotations

import math
import re
import time
import zlib
from collections import Counter
from functools import lru_cache

import httpx
import numpy as np

from ..config import get_settings

settings = get_settings()

STOPWORDS = frozenset(
    """a about above after again all also am an and any are as at be because been before being
    below between both but by can could did do does doing down during each few for from further
    had has have having he her here hers him his how i if in into is it its just me more most my
    no nor not now of off on once only or other our out over own same she should so some such
    than that the their them then there these they this those through to too under until up us
    very was we were what when where which while who whom why will with would you your yours
    tell please give show explain describe""".split()
)
_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)


def stem(word: str) -> str:
    """Tiny suffix stripper - enough to match plural/verb forms."""
    for suf in ("ingly", "edly", "ing", "ies", "ied", "ed", "es", "ly", "s"):
        if word.endswith(suf) and len(word) - len(suf) >= 3:
            if suf in ("ies", "ied"):
                return word[: -len(suf)] + "y"
            return word[: -len(suf)]
    return word


def tokenize(text: str, keep_stopwords: bool = False) -> list[str]:
    toks = [w.lower() for w in _WORD_RE.findall(text)]
    if not keep_stopwords:
        toks = [t for t in toks if t not in STOPWORDS]
    return [stem(t) for t in toks]


def _normalize(mat: np.ndarray) -> np.ndarray:
    mat = np.asarray(mat, dtype=np.float32)
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return mat / norms


class EmbeddingError(Exception):
    pass


class BaseEmbedder:
    model_id: str
    provider: str

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        raise NotImplementedError

    def embed_query(self, text: str) -> np.ndarray:
        return self.embed_documents([text])[0]


class LocalHashEmbedder(BaseEmbedder):
    provider = "local"

    def __init__(self, dim: int):
        self.dim = dim
        self.model_id = f"local-hash-v1:{dim}"

    def _vec(self, text: str) -> np.ndarray:
        v = np.zeros(self.dim, dtype=np.float32)
        toks = tokenize(text)
        feats: Counter[str] = Counter(toks)
        for a, b in zip(toks, toks[1:]):
            feats[f"{a}_{b}"] += 0.5  # bigrams get half weight
        for feat, tf in feats.items():
            h = zlib.crc32(feat.encode("utf-8"))
            sign = 1.0 if (zlib.crc32(feat.encode("utf-8"), 7) & 1) else -1.0
            v[h % self.dim] += sign * (1.0 + math.log(tf) if tf >= 1 else tf)
        return v

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        return _normalize(np.stack([self._vec(t) for t in texts]))


def _post_with_retry(url: str, *, headers: dict, json: dict, tries: int = 3) -> dict:
    last = ""
    for attempt in range(tries):
        try:
            r = httpx.post(url, headers=headers, json=json, timeout=60)
        except httpx.HTTPError as exc:
            last = f"network error: {exc.__class__.__name__}"
        else:
            if r.status_code < 300:
                return r.json()
            last = f"HTTP {r.status_code}: {r.text[:300]}"
            if r.status_code not in (429, 500, 502, 503, 504):
                break
        time.sleep(1.5 * (attempt + 1))
    raise EmbeddingError(last)


class OpenAIEmbedder(BaseEmbedder):
    provider = "openai"

    def __init__(self):
        self.model = settings.openai_embedding_model
        self.dim = settings.embedding_dim
        self.model_id = f"openai:{self.model}:{self.dim}"

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        out: list[list[float]] = []
        for i in range(0, len(texts), 64):
            data = _post_with_retry(
                f"{settings.openai_base_url.rstrip('/')}/embeddings",
                headers={"Authorization": f"Bearer {settings.openai_api_key}"},
                json={"model": self.model, "input": texts[i : i + 64], "dimensions": self.dim},
            )
            out.extend(d["embedding"] for d in sorted(data["data"], key=lambda d: d["index"]))
        return _normalize(np.array(out, dtype=np.float32))


class GeminiEmbedder(BaseEmbedder):
    provider = "gemini"

    def __init__(self):
        self.model = settings.gemini_embedding_model
        self.dim = settings.embedding_dim
        self.model_id = f"gemini:{self.model}:{self.dim}"

    def _batch(self, texts: list[str], task: str) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), 50):
            data = _post_with_retry(
                f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:batchEmbedContents",
                headers={"x-goog-api-key": settings.gemini_api_key},
                json={
                    "requests": [
                        {
                            "model": f"models/{self.model}",
                            "content": {"parts": [{"text": t}]},
                            "taskType": task,
                            "outputDimensionality": self.dim,
                        }
                        for t in texts[i : i + 50]
                    ]
                },
            )
            out.extend(e["values"] for e in data["embeddings"])
        return out

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        return _normalize(np.array(self._batch(texts, "RETRIEVAL_DOCUMENT"), dtype=np.float32))

    def embed_query(self, text: str) -> np.ndarray:
        return _normalize(np.array(self._batch([text], "RETRIEVAL_QUERY"), dtype=np.float32))[0]


@lru_cache
def get_embedder() -> BaseEmbedder:
    provider = settings.resolved_llm_provider
    if provider == "openai":
        return OpenAIEmbedder()
    if provider == "gemini":
        return GeminiEmbedder()
    return LocalHashEmbedder(settings.embedding_dim)
