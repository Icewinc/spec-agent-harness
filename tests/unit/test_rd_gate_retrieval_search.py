"""Version-isolated hybrid retrieval checks for the RD gate platform.

The retrieval contract is deliberately strict: the parent ``controlled_docs``
row is the only source of truth for version filtering, results must carry page
anchors, and the keyword channel performs deterministic bilingual expansion via
the versioned terminology table.
"""

from __future__ import annotations

import pytest

from services.rd_gate.retrieval.embedding import hash_embedding
from services.rd_gate.retrieval.repository import (
    ChunkRecord,
    DocumentRecord,
    InMemoryChunkRepository,
)
from services.rd_gate.retrieval.search import (
    RankedChunk,
    SearchQuery,
    search_chunks,
)
from services.rd_gate.seeds import load_seed_payload
from services.rd_gate.seeds.terminology import Terminology, load_terminology


def _seed_records() -> tuple[list[DocumentRecord], list[ChunkRecord]]:
    payload = load_seed_payload()
    docs = [
        DocumentRecord(
            doc_id=doc.doc_id,
            target_component=doc.target_component,
            doc_category=doc.doc_category,
            rev_version=doc.rev_version,
            effective_status=doc.effective_status,
        )
        for doc in payload.docs
    ]
    by_doc = {doc.doc_id: doc for doc in payload.docs}
    chunks = [
        ChunkRecord(
            chunk_id=chunk.chunk_id,
            doc_id=chunk.doc_id,
            target_component=by_doc[chunk.doc_id].target_component,
            rev_version=by_doc[chunk.doc_id].rev_version,
            doc_category=by_doc[chunk.doc_id].doc_category,
            page_num=chunk.page_num,
            section_ref=chunk.section_ref,
            content=chunk.content,
            embedding=hash_embedding(chunk.content),
        )
        for chunk in payload.chunks
    ]
    return docs, chunks


def _repository() -> InMemoryChunkRepository:
    docs, chunks = _seed_records()
    return InMemoryChunkRepository(documents=docs, chunks=chunks)


def test_terminology_is_minimal_and_bidirectional() -> None:
    terminology = load_terminology()

    assert terminology.version
    assert terminology.entries, "terminology must contain entries"
    for entry in terminology.entries:
        assert entry.english and entry.chinese


def test_terminology_expands_chinese_query_to_english() -> None:
    terminology = load_terminology()

    expanded = terminology.expand("死区时间")

    assert "dead-time" in expanded or "dead time" in expanded


def test_search_returns_only_active_versions() -> None:
    repository = _repository()

    results = search_chunks(
        repository,
        SearchQuery(target_component="ESP32", rev_version="v3.1", text="live lock"),
    )

    assert results, "an active chunk must match"
    assert all(result.rev_version == "v3.1" for result in results)
    assert all(result.effective_status == "active" for result in results)


def test_search_never_leaks_superseded_chunks() -> None:
    repository = _repository()

    results = search_chunks(
        repository,
        SearchQuery(target_component="ESP32", rev_version="v3.1", text="CPU-3.21"),
    )

    assert results
    for result in results:
        assert result.doc_id == "esp32-soc-errata-v3.1"


def test_search_filters_by_parent_table_not_child_columns() -> None:
    """Tampering with the denormalised child columns must not bypass isolation."""
    docs, chunks = _seed_records()
    tampered = [
        chunk.model_copy(update={"rev_version": "v3.1"})
        if chunk.doc_id == "esp32-soc-errata-v2.6"
        else chunk
        for chunk in chunks
    ]
    repository = InMemoryChunkRepository(documents=docs, chunks=tampered)

    results = search_chunks(
        repository,
        SearchQuery(target_component="ESP32", rev_version="v3.1", text="CPU-3.21"),
    )

    assert results
    assert all(result.doc_id != "esp32-soc-errata-v2.6" for result in results)


def test_search_requires_page_anchors() -> None:
    docs, chunks = _seed_records()
    anchorless = [
        chunk.model_copy(update={"page_num": 0})
        if chunk.chunk_id.endswith("cpu-3.21")
        else chunk
        for chunk in chunks
    ]
    repository = InMemoryChunkRepository(documents=docs, chunks=anchorless)

    results = search_chunks(
        repository,
        SearchQuery(target_component="ESP32", rev_version="v3.1", text="CPU-3.21"),
    )

    assert all(result.page_num > 0 for result in results)
    assert all(result.section_ref for result in results)


def test_terminology_expansion_matches_substring_terms() -> None:
    """A term must match when the content contains it as part of a phrase."""
    terminology = load_terminology()

    # The datasheet says "Input voltage VIN", not "voltage rating"; the table
    # must use the wording that actually appears in the controlled documents.
    assert "input voltage" in terminology.expand("耐压")
    assert "耐压" in terminology.expand("input voltage")


def test_keyword_score_ranks_matching_chunk_above_unrelated() -> None:
    from services.rd_gate.retrieval.search import keyword_score

    query = "死区时间"
    terms = load_terminology()

    matching = keyword_score(query, "14-ns adaptive dead-time control", terms)
    unrelated = keyword_score(
        query, "Input voltage VIN: –0.3 V (min) to 100 V (max).", terms
    )

    assert matching > 0.0
    assert matching > unrelated


def test_search_ranks_the_relevant_chunk_first() -> None:
    """A query naming a specific term must put that chunk at the top."""
    repository = _repository()

    results = search_chunks(
        repository,
        SearchQuery(target_component="LM5146", rev_version="Rev A", text="死区时间"),
    )

    assert results
    assert "dead-time" in results[0].content


def test_search_recalls_english_chunk_from_chinese_query() -> None:
    """Bilingual recall is the keyword channel's job via the terminology table."""
    repository = _repository()

    results = search_chunks(
        repository,
        SearchQuery(target_component="LM5146", rev_version="Rev A", text="死区时间"),
    )

    assert results, "Chinese query must reach the dead-time chunk"
    assert any("dead-time" in result.content for result in results)


def test_search_recalls_chunk_from_english_query() -> None:
    repository = _repository()

    results = search_chunks(
        repository,
        SearchQuery(
            target_component="LM5146", rev_version="Rev A", text="dead-time control"
        ),
    )

    assert results
    assert any("dead-time" in result.content for result in results)


def test_search_returns_empty_for_unknown_version() -> None:
    repository = _repository()

    results = search_chunks(
        repository,
        SearchQuery(target_component="ESP32", rev_version="v9.9", text="live lock"),
    )

    assert results == []


def test_search_results_are_ranked_and_bounded() -> None:
    repository = _repository()

    results = search_chunks(
        repository,
        SearchQuery(
            target_component="ESP32", rev_version="v3.1", text="live lock", limit=2
        ),
    )

    assert len(results) <= 2
    assert [result.score for result in results] == sorted(
        (result.score for result in results), reverse=True
    )


def test_ranked_chunk_exposes_required_anchor_fields() -> None:
    repository = _repository()

    results = search_chunks(
        repository,
        SearchQuery(target_component="ESP32", rev_version="v3.1", text="live lock"),
    )

    assert results
    first = results[0]
    assert isinstance(first, RankedChunk)
    assert first.doc_id and first.rev_version and first.section_ref
    assert first.page_num > 0


def test_terminology_rejects_empty_entries() -> None:
    with pytest.raises(ValueError):
        Terminology(version="1.0", entries=[])
