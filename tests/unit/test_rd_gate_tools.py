"""Parameterised read-only tool checks for the RD gate platform.

The model must never write SQL or reach a write endpoint. These tests pin the
read-only tool surface and the version isolation it must preserve.
"""

from __future__ import annotations

import pytest

from services.rd_gate.retrieval.embedding import hash_embedding
from services.rd_gate.retrieval.repository import (
    ChunkRecord,
    DocumentRecord,
    InMemoryChunkRepository,
)
from services.rd_gate.tools.readonly import (
    DocVersion,
    JobSummary,
    ReadOnlyTools,
)


def _repository() -> InMemoryChunkRepository:
    from services.rd_gate.seeds import load_seed_payload

    payload = load_seed_payload()
    by_doc = {doc.doc_id: doc for doc in payload.docs}
    documents = [
        DocumentRecord(
            doc_id=doc.doc_id,
            target_component=doc.target_component,
            doc_category=doc.doc_category,
            rev_version=doc.rev_version,
            effective_status=doc.effective_status,
        )
        for doc in payload.docs
    ]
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
    return InMemoryChunkRepository(documents=documents, chunks=chunks)


def _tools() -> ReadOnlyTools:
    return ReadOnlyTools(repository=_repository(), job_history=[])


def test_get_active_doc_versions_lists_only_active() -> None:
    tools = _tools()

    versions = tools.get_active_doc_versions("ESP32")

    assert versions
    assert all(isinstance(version, DocVersion) for version in versions)
    assert all(version.effective_status == "active" for version in versions)
    assert all(version.target_component == "ESP32" for version in versions)


def test_get_active_doc_versions_is_empty_for_unknown_component() -> None:
    tools = _tools()

    assert tools.get_active_doc_versions("NOT-A-PART") == []


def test_search_controlled_docs_returns_anchored_hits() -> None:
    tools = _tools()

    hits = tools.search_controlled_docs(
        target_component="LM5146", rev_version="Rev A", text="死区时间"
    )

    assert hits
    for hit in hits:
        assert hit.page_num > 0
        assert hit.section_ref
        assert hit.rev_version == "Rev A"


def test_search_controlled_docs_rejects_blank_query() -> None:
    tools = _tools()

    with pytest.raises(ValueError):
        tools.search_controlled_docs(
            target_component="LM5146", rev_version="Rev A", text="   "
        )


def test_lookup_errata_by_code_finds_active_entry() -> None:
    tools = _tools()

    hits = tools.lookup_errata_by_code("CPU-3.21", target_component="ESP32")

    assert hits
    assert any("CPU-3.21" in hit.section_ref for hit in hits)
    assert all(hit.effective_status == "active" for hit in hits)


def test_lookup_errata_by_code_returns_empty_for_unknown_code() -> None:
    tools = _tools()

    assert tools.lookup_errata_by_code("CPU-9.99", target_component="ESP32") == []


def test_get_job_history_returns_summaries() -> None:
    tools = ReadOnlyTools(
        repository=_repository(),
        job_history=[
            JobSummary(
                job_id="job-1",
                job_type="esp32_panic",
                target_component="ESP32",
                current_state="COMPLETED",
                gate_decision="FALLBACK",
            )
        ],
    )

    history = tools.get_job_history(target_component="ESP32")

    assert [summary.job_id for summary in history] == ["job-1"]
    assert isinstance(history[0], JobSummary)


def test_tools_expose_no_write_operations() -> None:
    """The tool surface must stay read-only: no insert/update/delete verbs."""
    public = [name for name in dir(ReadOnlyTools) if not name.startswith("_")]

    forbidden = ("insert", "update", "delete", "drop", "write", "execute", "exec")
    offenders = [
        name for name in public if any(verb in name.lower() for verb in forbidden)
    ]

    assert offenders == [], f"read-only tools must not expose write verbs: {offenders}"


def test_tools_reject_raw_sql_arguments() -> None:
    """A SQL fragment passed as a query must not reach the database."""
    tools = _tools()

    hits = tools.search_controlled_docs(
        target_component="LM5146",
        rev_version="Rev A",
        text="'; DROP TABLE doc_chunks; --",
    )

    # The text is treated as a literal search term, never as SQL.
    assert all(hit.rev_version == "Rev A" for hit in hits)
