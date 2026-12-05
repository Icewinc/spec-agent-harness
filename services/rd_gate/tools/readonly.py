"""Parameterised read-only tool set for the RD gate platform.

This module is the only data-access surface exposed to a model. It offers
strongly typed read-only functions bound to version-isolated parameters; there
is deliberately no way to pass SQL, and no write operation exists here at all.
"""

from __future__ import annotations

from pydantic import BaseModel

from services.rd_gate.retrieval.embedding import Embedder, HashEmbedder
from services.rd_gate.retrieval.repository import ChunkRepository
from services.rd_gate.retrieval.search import RankedChunk, SearchQuery, search_chunks


class DocVersion(BaseModel):
    """An active controlled document version for one component."""

    doc_id: str
    target_component: str
    doc_category: str
    rev_version: str
    effective_status: str


class JobSummary(BaseModel):
    """A read-only summary of a diagnosis job."""

    job_id: str
    job_type: str
    target_component: str
    current_state: str
    gate_decision: str


class ReadOnlyTools:
    """Read-only query tools bound to the version-isolated chunk repository.

    Every method takes explicit, typed parameters. No method accepts SQL, and
    no method mutates state — writes belong to the deterministic state machine
    and the human review endpoint, never to a model-facing tool.
    """

    def __init__(
        self,
        *,
        repository: ChunkRepository,
        job_history: list[JobSummary],
        embedder: Embedder | None = None,
    ) -> None:
        self._repository = repository
        self._job_history = list(job_history)
        self._embedder = embedder if embedder is not None else HashEmbedder()

    def get_active_doc_versions(self, target_component: str) -> list[DocVersion]:
        """Return the active controlled document versions for a component."""
        if not target_component.strip():
            raise ValueError("target_component must not be blank")

        seen: dict[str, DocVersion] = {}
        for rev_version in self._active_revisions(target_component):
            for document, _ in self._repository.fetch_candidates(
                target_component=target_component, rev_version=rev_version
            ):
                seen.setdefault(
                    document.doc_id,
                    DocVersion(
                        doc_id=document.doc_id,
                        target_component=document.target_component,
                        doc_category=document.doc_category,
                        rev_version=document.rev_version,
                        effective_status=document.effective_status,
                    ),
                )
        return sorted(seen.values(), key=lambda version: version.doc_id)

    def search_controlled_docs(
        self,
        *,
        target_component: str,
        rev_version: str,
        text: str,
        limit: int = 5,
    ) -> list[RankedChunk]:
        """Search version-isolated chunks and return page-anchored hits."""
        if not text.strip():
            raise ValueError("text must not be blank")

        return search_chunks(
            self._repository,
            SearchQuery(
                target_component=target_component,
                rev_version=rev_version,
                text=text,
                limit=limit,
            ),
            embedder=self._embedder,
        )

    def lookup_errata_by_code(
        self, code: str, *, target_component: str
    ) -> list[RankedChunk]:
        """Find active errata entries whose section reference names ``code``."""
        if not code.strip():
            raise ValueError("code must not be blank")

        hits: list[RankedChunk] = []
        for rev_version in self._active_revisions(target_component):
            for hit in search_chunks(
                self._repository,
                SearchQuery(
                    target_component=target_component,
                    rev_version=rev_version,
                    text=code,
                    limit=50,
                ),
                embedder=self._embedder,
            ):
                if code.lower() in hit.section_ref.lower():
                    hits.append(hit)
        return hits

    def get_job_history(self, *, target_component: str) -> list[JobSummary]:
        """Return read-only job summaries for a component."""
        if not target_component.strip():
            raise ValueError("target_component must not be blank")

        return [
            summary
            for summary in self._job_history
            if summary.target_component == target_component
        ]

    def _active_revisions(self, target_component: str) -> list[str]:
        return self._repository.active_revisions(target_component=target_component)
