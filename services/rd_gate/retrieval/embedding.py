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
import math
import re
import struct
import unicodedata
from collections.abc import Iterator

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
