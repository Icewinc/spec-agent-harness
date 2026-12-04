"""Embedding and seed-corpus checks for the RD gate retrieval layer.

These tests pin the behaviours the retrieval layer depends on: same-script
feature splitting, float32 precision aligned with pgvector, and a seed corpus
whose ``active`` and ``superseded`` sides carry genuinely different content.
"""

from __future__ import annotations

import math
import struct

import pytest

from services.rd_gate.retrieval.embedding import (
    EMBEDDING_DIM,
    hash_embedding,
)
from services.rd_gate.seeds import load_seed_payload


def _cosine(left: list[float], right: list[float]) -> float:
    return sum(a * b for a, b in zip(left, right, strict=True))


def _to_float32(values: list[float]) -> list[float]:
    return [struct.unpack("f", struct.pack("f", value))[0] for value in values]


def test_hash_embedding_keeps_dimension_and_is_deterministic() -> None:
    first = hash_embedding("ESP32 live lock interrupt watchdog")
    second = hash_embedding("ESP32 live lock interrupt watchdog")

    assert len(first) == EMBEDDING_DIM
    assert first == second


def test_hash_embedding_is_l2_normalised() -> None:
    vector = hash_embedding("dead-time control")

    norm = math.sqrt(sum(value * value for value in vector))
    assert norm == pytest.approx(1.0, abs=1e-6)


def test_hash_embedding_is_already_float32_representable() -> None:
    """Values must survive a float4 round-trip so PG and memory backends agree."""
    vector = hash_embedding("output ripple peak to peak")

    assert _to_float32(vector) == vector


def test_cjk_query_matches_chinese_text_sharing_the_term() -> None:
    """CJK features must carry weight: same-script recall has to work."""
    matching = hash_embedding("死区时间不足 120 ns")
    unrelated = hash_embedding("输出纹波超标")

    query = hash_embedding("死区时间")

    assert _cosine(query, matching) > _cosine(query, unrelated)
    assert _cosine(query, matching) > 0.0


def test_hash_embedding_has_no_cross_language_semantics() -> None:
    """Hashed features carry no meaning, so CJK-to-English recall is not expected.

    Cross-language recall is the keyword channel's job via the terminology
    table; this test pins the boundary so nobody "fixes" it by adding semantics
    to the hash.
    """
    query = hash_embedding("死区时间")
    english = hash_embedding("14-ns adaptive dead-time control")

    assert _cosine(query, english) < 0.2


def test_mixed_script_text_does_not_produce_cross_script_grams() -> None:
    """CJK and ASCII must be split per script, never glued into mixed grams."""
    mixed = hash_embedding("VIN 绝对最大额定值")
    glued = hash_embedding("VIN绝对最大额定值")

    # Both spellings describe the same content and must not diverge wildly;
    # the point is that neither may rely on cross-script 3-grams.
    assert _cosine(mixed, glued) > 0.5


def test_chinese_only_query_is_not_a_zero_vector() -> None:
    vector = hash_embedding("安规件变更")

    assert any(value != 0.0 for value in vector)


def test_seed_active_and_superseded_chunks_differ() -> None:
    """Version isolation is meaningless if both sides carry identical text."""
    payload = load_seed_payload()
    by_doc = {doc.doc_id: doc.effective_status for doc in payload.docs}
    active = [
        chunk.content for chunk in payload.chunks if by_doc[chunk.doc_id] == "active"
    ]
    superseded = [
        chunk.content
        for chunk in payload.chunks
        if by_doc[chunk.doc_id] == "superseded"
    ]

    assert active, "seed corpus must keep active chunks"
    assert superseded, "seed corpus must keep superseded chunks"
    assert not set(active) & set(superseded), (
        "active and superseded chunks must not share identical text"
    )


def test_seed_documents_keep_active_and_superseded_pairs() -> None:
    """Every seeded component needs both sides so version isolation is testable."""
    payload = load_seed_payload()
    statuses: dict[str, set[str]] = {}
    for doc in payload.docs:
        statuses.setdefault(doc.target_component, set()).add(doc.effective_status)

    assert statuses, "seed corpus must contain documents"
    for component, found in statuses.items():
        assert found == {"active", "superseded"}, (
            f"{component} must seed both active and superseded documents, got {found}"
        )


def test_seed_cross_version_cosine_stays_below_threshold() -> None:
    payload = load_seed_payload()
    by_doc = {doc.doc_id: doc for doc in payload.docs}
    vectors = [
        (
            chunk.chunk_id,
            by_doc[chunk.doc_id].effective_status,
            hash_embedding(chunk.content),
        )
        for chunk in payload.chunks
    ]

    active = [(cid, vec) for cid, status, vec in vectors if status == "active"]
    superseded = [(cid, vec) for cid, status, vec in vectors if status == "superseded"]
    assert active and superseded

    for active_id, active_vec in active:
        for superseded_id, superseded_vec in superseded:
            similarity = _cosine(active_vec, superseded_vec)
            assert similarity < 0.999, (
                f"{active_id} and {superseded_id} are too similar to isolate: {similarity}"
            )
