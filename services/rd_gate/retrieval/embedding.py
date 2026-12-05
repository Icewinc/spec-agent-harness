"""Deterministic, offline hash embeddings for the RD gate retrieval layer.

The embedding is a signed feature-hashing projection: text is split into
same-script features (ASCII words plus character 3-grams, CJK 2-grams plus
single characters), each feature is hashed into one of 384 signed buckets, and
the result is L2-normalised in ``float32``.

Two properties matter for the gate platform:

* **Determinism** — identical text always yields an identical vector, so CI and
  offline runs reproduce exactly without an embedding service.
* **Cross-backend agreement** — every component is exactly representable as a
  ``float32``, matching pgvector's ``vector`` storage, so the PostgreSQL backend
  and the in-memory test backend cannot disagree on ordering.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import struct
import unicodedata
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Protocol

EMBEDDING_DIM = 384

_ASCII_WORD_RE = re.compile(r"[a-z0-9]+")
_CJK_RUN_RE = re.compile(r"[㐀-䶿一-鿿]+")
_WHITESPACE_RE = re.compile(r"\s+")


def _normalise(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", unicodedata.normalize("NFKC", text).lower()).strip()


def _ascii_features(segment: str) -> Iterator[str]:
    """Word features plus character 3-grams over an ASCII-only segment."""
    for word in _ASCII_WORD_RE.findall(segment):
        yield f"w:{word}"

    compact = segment.replace(" ", "")
    if len(compact) <= 3:
        if compact:
            yield f"c:{compact}"
        return
    for index in range(len(compact) - 2):
        yield f"c:{compact[index : index + 3]}"


def _cjk_features(segment: str) -> Iterator[str]:
    """Character 2-grams plus single characters over a CJK-only segment."""
    for index in range(len(segment) - 1):
        yield f"c:{segment[index : index + 2]}"
    for char in segment:
        yield f"c:{char}"


def _features(text: str) -> Iterator[str]:
    """Split text into features, keeping each feature within a single script.

    CJK runs are extracted first and the remainder is fed to the ASCII path, so
    mixed-script input such as ``VIN 绝对最大额定值`` never produces glued grams
    like ``in绝``.
    """
    remainder = _CJK_RUN_RE.sub(" ", text)
    yield from _ascii_features(remainder)
    for run in _CJK_RUN_RE.findall(text):
        yield from _cjk_features(run)


def _to_float32(value: float) -> float:
    rounded: float = struct.unpack("f", struct.pack("f", value))[0]
    return rounded


def hash_embedding(text: str) -> list[float]:
    """Return a deterministic, L2-normalised 384-dimensional hash embedding."""
    vector = [0.0] * EMBEDDING_DIM
    for feature in _features(_normalise(text)):
        digest = hashlib.sha256(feature.encode("utf-8")).digest()
        bucket = int.from_bytes(digest[:4], "big") % EMBEDDING_DIM
        vector[bucket] += 1.0 if digest[4] & 1 else -1.0

    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0.0:
        vector[0] = 1.0
        return vector
    # Normalise then round-trip through float32 so the stored vector is exactly
    # what pgvector will hold; the two backends must never disagree on ordering.
    return [_to_float32(value / norm) for value in vector]


class Embedder(Protocol):
    """A pluggable text-to-vector backend.

    ``embed_id`` names the vector space; rows produced by different embedders
    must never share a column without a reload, so the id is persisted alongside
    each vector. ``dimension`` lets callers reject a mismatch before writing.
    """

    embed_id: str
    dimension: int

    def embed_one(self, text: str) -> list[float]:
        """Return the embedding of a single string."""
        ...


class HashEmbedder:
    """Deterministic, dependency-free embedder used by CI and offline runs."""

    embed_id = "hash-v1"
    dimension = EMBEDDING_DIM

    def embed_one(self, text: str) -> list[float]:
        return hash_embedding(text)


class OllamaEmbedder:
    """Local multilingual embedder backed by Ollama's ``bge-m3`` model.

    It speaks only to a loopback Ollama instance via the standard library, so it
    adds no dependency and makes no outbound call.
    """

    embed_id = "bge-m3"
    dimension = 1024

    def __init__(self, *, url: str | None = None, model: str | None = None) -> None:
        self._url = (url or os.environ.get("RD_GATE_OLLAMA_URL", "")).strip() or (
            "http://127.0.0.1:11434"
        )
        self._model = (model or os.environ.get("RD_GATE_EMBED_MODEL", "")).strip() or (
            "bge-m3"
        )

    def embed_one(self, text: str) -> list[float]:
        payload = json.dumps({"model": self._model, "input": text}).encode("utf-8")
        request = urllib.request.Request(
            f"{self._url}/api/embed",
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                body = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, OSError) as exc:
            raise RuntimeError(
                f"cannot reach Ollama at {self._url}; start it or use RD_GATE_EMBEDDER=hash"
            ) from exc
        embeddings = body.get("embeddings") or []
        if not embeddings or len(embeddings[0]) != self.dimension:
            raise RuntimeError(
                f"Ollama model {self._model!r} returned an unexpected embedding shape"
            )
        return [float(value) for value in embeddings[0]]


def get_embedder() -> Embedder:
    """Return the configured embedder (CI default: hash)."""
    backend = os.environ.get("RD_GATE_EMBEDDER", "").strip().lower() or "hash"
    if backend == "hash":
        return HashEmbedder()
    if backend == "ollama":
        return OllamaEmbedder()
    raise ValueError(
        f"unknown RD_GATE_EMBEDDER {backend!r}; expected 'hash' or 'ollama'"
    )
