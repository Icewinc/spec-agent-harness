"""Version-isolated hybrid search over controlled document chunks.

Results are produced by reciprocal rank fusion of two channels:

* a **vector channel** using the deterministic hash embedding, and
* a **keyword channel** that expands the query through the versioned bilingual
  terminology table, giving deterministic cross-language recall without a
  translation model.

Every result must carry a page anchor; chunks without one are dropped rather
than ranked, because an unanchored citation cannot be audited.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from pydantic import BaseModel, Field

from services.rd_gate.retrieval.embedding import Embedder, HashEmbedder
from services.rd_gate.retrieval.repository import (
    ChunkRecord,
    ChunkRepository,
    DocumentRecord,
)
from services.rd_gate.seeds.terminology import Terminology, load_terminology

RRF_K = 60
DEFAULT_LIMIT = 5

# Below this cosine a vector score is noise rather than a match. Measured on the
# seed corpus: genuine matches score 0.27-0.56, cross-script noise stays under
# 0.06. Keeping the floor explicit stops a random hash collision from
# outranking an exact keyword hit.
VECTOR_SIGNAL_FLOOR = 0.15

_TOKEN_RE = re.compile(r"[a-z0-9]+")


class SearchQuery(BaseModel):
    """A version-scoped search request."""

    target_component: str = Field(min_length=1)
    rev_version: str = Field(min_length=1)
    text: str = Field(min_length=1)
    limit: int = Field(default=DEFAULT_LIMIT, gt=0)


class RankedChunk(BaseModel):
    """A search hit carrying the anchor fields required for auditable citation."""

    chunk_id: str
    doc_id: str
    rev_version: str
    effective_status: str
    target_component: str
    page_num: int
    section_ref: str
    content: str
    score: float


def _tokenise(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def keyword_score(query: str, content: str, terminology: Terminology) -> float:
    """Score keyword overlap between a query and a chunk.

    Terms come from two sources: ASCII words in the query itself, and the
    terminology table's bilingual expansion. Expansion terms are weighted higher
    because they encode a curated domain equivalence, and CJK queries are not
    split into single characters — per-character matching dilutes the signal and
    ranks unrelated chunks alongside the relevant one.
    """
    haystack = content.lower()
    score = 0.0

    for word in _tokenise(query):
        if word in haystack:
            score += 1.0

    for entry in terminology.entries:
        english = entry.english.lower()
        chinese = entry.chinese
        query_has_term = english in query.lower() or chinese in query
        if not query_has_term:
            continue
        if english in haystack or chinese in content:
            score += 2.0

    return score


def _cosine(left: Sequence[float], right: Sequence[float]) -> float:
    return sum(a * b for a, b in zip(left, right, strict=True))


def _reciprocal_rank_fusion(
    channels: Sequence[tuple[Sequence[str], dict[str, float]]],
) -> dict[str, float]:
    """Fuse ranked id lists into a single reciprocal-rank score map.

    A channel only contributes when it actually discriminates. The hash
    embedding has no cross-language semantics, so a Chinese query against
    English chunks yields noise-level vector scores; fusing those would let an
    unrelated chunk outrank the chunk the keyword channel matched exactly.
    Measured on the seed corpus, a genuine vector match scores above
    ``VECTOR_SIGNAL_FLOOR`` while cross-script noise stays far below it, so a
    channel whose best score does not clear the floor is skipped entirely.
    """
    fused: dict[str, float] = {}
    for ranking, scores in channels:
        if not ranking or max(scores.values(), default=0.0) <= VECTOR_SIGNAL_FLOOR:
            continue
        for rank, chunk_id in enumerate(ranking, start=1):
            fused[chunk_id] = fused.get(chunk_id, 0.0) + 1.0 / (RRF_K + rank)
    return fused


def search_chunks(
    repository: ChunkRepository,
    query: SearchQuery,
    *,
    terminology: Terminology | None = None,
    embedder: Embedder | None = None,
) -> list[RankedChunk]:
    """Search active chunks for one version scope and return ranked hits."""
    table = terminology if terminology is not None else load_terminology()
    # The query vector must come from the same embedder that produced the stored
    # vectors, otherwise the two live in different spaces and ranking is noise.
    active_embedder = embedder if embedder is not None else HashEmbedder()
    candidates = repository.fetch_candidates(
        target_component=query.target_component,
        rev_version=query.rev_version,
    )

    # An unanchored chunk cannot be cited, so it never enters ranking.
    anchored = [
        (document, chunk)
        for document, chunk in candidates
        if chunk.page_num > 0 and chunk.section_ref.strip()
    ]
    if not anchored:
        return []

    query_vector = active_embedder.embed_one(query.text)

    vector_scores = {
        chunk.chunk_id: _cosine(query_vector, chunk.embedding) for _, chunk in anchored
    }
    keyword_scores = {
        chunk.chunk_id: keyword_score(query.text, chunk.content, table)
        for _, chunk in anchored
    }

    vector_order = sorted(
        vector_scores, key=lambda chunk_id: (-vector_scores[chunk_id], chunk_id)
    )
    keyword_order = sorted(
        keyword_scores, key=lambda chunk_id: (-keyword_scores[chunk_id], chunk_id)
    )
    fused = _reciprocal_rank_fusion(
        ((vector_order, vector_scores), (keyword_order, keyword_scores))
    )

    by_id: dict[str, tuple[DocumentRecord, ChunkRecord]] = {
        chunk.chunk_id: (document, chunk) for document, chunk in anchored
    }
    ranked = sorted(fused, key=lambda chunk_id: (-fused[chunk_id], chunk_id))

    results: list[RankedChunk] = []
    for chunk_id in ranked[: query.limit]:
        document, chunk = by_id[chunk_id]
        results.append(
            RankedChunk(
                chunk_id=chunk.chunk_id,
                doc_id=document.doc_id,
                rev_version=document.rev_version,
                effective_status=document.effective_status,
                target_component=document.target_component,
                page_num=chunk.page_num,
                section_ref=chunk.section_ref,
                content=chunk.content,
                score=fused[chunk_id],
            )
        )
    return results
