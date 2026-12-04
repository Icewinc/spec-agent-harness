"""Chunk repositories for version-isolated retrieval.

The parent ``controlled_docs`` row is the only source of truth for version
filtering. ``doc_chunks`` carries denormalised ``target_component`` /
``rev_version`` / ``doc_category`` columns purely to support indexing, and the
repository never trusts them for filtering — a tampered child row must not be
able to smuggle a superseded chunk into an active-version search.
"""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel, Field


class DocumentRecord(BaseModel):
    """A controlled document row, the authority for version and status."""

    doc_id: str = Field(min_length=1)
    target_component: str = Field(min_length=1)
    doc_category: str = Field(min_length=1)
    rev_version: str = Field(min_length=1)
    effective_status: str = Field(min_length=1)


class ChunkRecord(BaseModel):
    """A page-anchored excerpt with its deterministic embedding."""

    chunk_id: str = Field(min_length=1)
    doc_id: str = Field(min_length=1)
    target_component: str = Field(min_length=1)
    rev_version: str = Field(min_length=1)
    doc_category: str = Field(min_length=1)
    page_num: int
    section_ref: str
    content: str = Field(min_length=1)
    embedding: list[float]


class ChunkRepository(Protocol):
    """Read-only access to active, page-anchored chunks for one version scope."""

    def fetch_candidates(
        self, *, target_component: str, rev_version: str
    ) -> list[tuple[DocumentRecord, ChunkRecord]]:
        """Return ``(document, chunk)`` pairs scoped to the active version.

        Implementations must filter on the parent document's ``rev_version`` and
        ``effective_status``, never on the child's denormalised columns.
        """
        ...

    def active_revisions(self, *, target_component: str) -> list[str]:
        """Return the revisions that currently hold an active document."""
        ...


class InMemoryChunkRepository:
    """In-memory repository used by unit tests and offline evaluation.

    It mirrors the PostgreSQL backend's join semantics so both backends agree
    on filtering and ordering.
    """

    def __init__(
        self, *, documents: list[DocumentRecord], chunks: list[ChunkRecord]
    ) -> None:
        self._documents = {document.doc_id: document for document in documents}
        self._chunks = list(chunks)

    def fetch_candidates(
        self, *, target_component: str, rev_version: str
    ) -> list[tuple[DocumentRecord, ChunkRecord]]:
        candidates: list[tuple[DocumentRecord, ChunkRecord]] = []
        for chunk in self._chunks:
            document = self._documents.get(chunk.doc_id)
            if document is None:
                continue
            # Parent table is authoritative: the child's own rev_version and
            # target_component are deliberately ignored here.
            if document.effective_status != "active":
                continue
            if document.target_component != target_component:
                continue
            if document.rev_version != rev_version:
                continue
            candidates.append((document, chunk))
        return candidates

    def active_revisions(self, *, target_component: str) -> list[str]:
        revisions = {
            document.rev_version
            for document in self._documents.values()
            if document.effective_status == "active"
            and document.target_component == target_component
        }
        return sorted(revisions)
