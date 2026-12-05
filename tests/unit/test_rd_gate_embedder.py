"""Embedder plug-in checks.

The hash embedder backs CI (zero dependency, deterministic); the Ollama embedder
backs local runs against a real multilingual model. Tests that need Ollama skip
cleanly when it is not reachable, so CI never depends on a local service.
"""

from __future__ import annotations

import os

import pytest

from services.rd_gate.retrieval.embedding import (
    EMBEDDING_DIM,
    HashEmbedder,
    OllamaEmbedder,
    get_embedder,
)

OLLAMA_URL = os.environ.get("RD_GATE_OLLAMA_URL", "http://127.0.0.1:11434").strip()


def _ollama_available() -> bool:
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=2):
            return True
    except (urllib.error.URLError, OSError):
        return False


requires_ollama = pytest.mark.skipif(
    not _ollama_available(), reason="Ollama is not reachable"
)


def test_hash_embedder_declares_id_and_dimension() -> None:
    embedder = HashEmbedder()

    assert embedder.embed_id == "hash-v1"
    assert embedder.dimension == EMBEDDING_DIM


def test_hash_embedder_is_deterministic() -> None:
    embedder = HashEmbedder()

    first = embedder.embed_one("dead-time control")
    second = embedder.embed_one("dead-time control")

    assert first == second
    assert len(first) == EMBEDDING_DIM


def test_hash_embedder_is_the_ci_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RD_GATE_EMBEDDER", raising=False)

    embedder = get_embedder()

    assert isinstance(embedder, HashEmbedder)


def test_get_embedder_selects_ollama_by_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RD_GATE_EMBEDDER", "ollama")

    embedder = get_embedder()

    assert isinstance(embedder, OllamaEmbedder)


def test_get_embedder_rejects_unknown_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RD_GATE_EMBEDDER", "not-a-backend")

    with pytest.raises(ValueError):
        get_embedder()


def test_ollama_embedder_declares_id_and_dimension() -> None:
    embedder = OllamaEmbedder()

    assert embedder.embed_id == "bge-m3"
    # bge-m3 always emits 1024 dimensions.
    assert embedder.dimension == 1024


@requires_ollama
def test_ollama_embedder_returns_1024_dimension() -> None:
    embedder = OllamaEmbedder()

    vector = embedder.embed_one("死区时间不足")

    assert len(vector) == 1024
    assert any(value != 0.0 for value in vector)


@requires_ollama
def test_ollama_embedder_ranks_chinese_query_to_english_term() -> None:
    """A Chinese query must rank the matching English term above unrelated ones."""
    embedder = OllamaEmbedder()

    def cosine(a: list[float], b: list[float]) -> float:
        return sum(x * y for x, y in zip(a, b, strict=True))

    query = embedder.embed_one("死区时间不足")
    dead_time = embedder.embed_one("14-ns adaptive dead-time control")
    unrelated = embedder.embed_one("Input voltage VIN: -0.3 V to 100 V.")

    assert cosine(query, dead_time) > cosine(query, unrelated)


@requires_ollama
def test_ollama_embedder_is_deterministic_within_tolerance() -> None:
    embedder = OllamaEmbedder()

    first = embedder.embed_one("output ripple")
    second = embedder.embed_one("output ripple")

    assert first == second
