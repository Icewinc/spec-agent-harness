"""Versioned public-document seed corpus for the RD gate platform.

Only short excerpts of public official vendor documents are stored. Embeddings
are never stored in the JSON: they are derived deterministically at write time
by :func:`services.rd_gate.retrieval.embedding.hash_embedding`, so CI and
offline environments reproduce identical vectors.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from importlib.resources import files
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field, model_validator

from services.rd_gate.retrieval.embedding import (
    EMBEDDING_DIM,
    Embedder,
    HashEmbedder,
    hash_embedding,
)
from services.rd_gate.seeds.pin_to_pin import load_pin_to_pin_library

if TYPE_CHECKING:
    from psycopg import AsyncConnection

__all__ = [
    "EMBEDDING_DIM",
    "DocCategory",
    "EffectiveStatus",
    "SeedChunk",
    "SeedDoc",
    "SeedLoadResult",
    "SeedPayload",
    "hash_embedding",
    "load_pin_to_pin_library",
    "load_seed_payload",
    "load_seeds",
    "vector_literal",
]

DocCategory = Literal["datasheet", "errata", "dvt_spec", "sop"]
EffectiveStatus = Literal["active", "superseded"]


class SeedDoc(BaseModel):
    """A controlled document record (metadata only)."""

    doc_id: str = Field(min_length=1)
    target_component: str = Field(min_length=1)
    doc_category: DocCategory
    rev_version: str = Field(min_length=1)
    effective_status: EffectiveStatus
    source_url: str = Field(min_length=1)
    license_note: str = Field(min_length=1)


class SeedChunk(BaseModel):
    """A page-anchored short excerpt belonging to a controlled document."""

    chunk_id: str = Field(min_length=1)
    doc_id: str = Field(min_length=1)
    page_num: int = Field(gt=0)
    section_ref: str = Field(min_length=1)
    content: str = Field(min_length=1)


class SeedPayload(BaseModel):
    """The complete seed corpus stored in ``controlled_docs.json``."""

    docs: list[SeedDoc]
    chunks: list[SeedChunk]

    @model_validator(mode="after")
    def _check_references(self) -> SeedPayload:
        doc_ids = [doc.doc_id for doc in self.docs]
        if len(set(doc_ids)) != len(doc_ids):
            raise ValueError("duplicate doc_id in seed payload")

        chunk_ids = [chunk.chunk_id for chunk in self.chunks]
        if len(set(chunk_ids)) != len(chunk_ids):
            raise ValueError("duplicate chunk_id in seed payload")

        unknown = {chunk.doc_id for chunk in self.chunks} - set(doc_ids)
        if unknown:
            raise ValueError(f"chunks reference unknown docs: {sorted(unknown)}")
        return self


@dataclass(frozen=True, slots=True)
class SeedLoadResult:
    """Number of documents and chunks written by a seed load."""

    docs: int
    chunks: int


def load_seed_payload() -> SeedPayload:
    """Load and validate the versioned seed corpus shipped with the platform."""
    raw = (
        files("services.rd_gate.seeds")
        .joinpath("controlled_docs.json")
        .read_text(encoding="utf-8")
    )
    return SeedPayload.model_validate(json.loads(raw))


def vector_literal(vector: Sequence[float]) -> str:
    """Render a vector in the text format accepted by pgvector."""
    return "[" + ",".join(f"{value:.12f}" for value in vector) + "]"


async def load_seeds(
    conn: AsyncConnection[Any],
    payload: SeedPayload | None = None,
    *,
    embedder: Embedder | None = None,
) -> SeedLoadResult:
    """Idempotently upsert the seed corpus into PostgreSQL.

    The function owns its transaction: it commits before returning when the
    caller's connection is not already inside an explicit transaction, so a
    pooled (non-autocommit) connection cannot silently roll the seeds back.

    Vectors are produced by ``embedder`` (hash by default, so CI needs nothing).
    Reloading under a different embedder purges rows from the other space first,
    so two vector spaces never share the table.
    """
    data = payload or load_seed_payload()
    docs_by_id = {doc.doc_id: doc for doc in data.docs}
    active = embedder if embedder is not None else HashEmbedder()

    chunk_rows: list[tuple[Any, ...]] = []
    for chunk in data.chunks:
        doc = docs_by_id[chunk.doc_id]
        chunk_rows.append(
            (
                chunk.chunk_id,
                chunk.doc_id,
                doc.target_component,
                doc.rev_version,
                doc.doc_category,
                chunk.page_num,
                chunk.section_ref,
                chunk.content,
                vector_literal(active.embed_one(chunk.content)),
                active.embed_id,
            )
        )

    async with conn.transaction():
        # Purge rows from any other embedder space so the table holds one space.
        await conn.execute(
            "DELETE FROM doc_chunks WHERE embedder_id <> %s", (active.embed_id,)
        )
        for doc in data.docs:
            await conn.execute(
                """
                INSERT INTO controlled_docs (
                    doc_id, target_component, doc_category, rev_version,
                    effective_status, source_url, license_note
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (doc_id) DO UPDATE SET
                    target_component = EXCLUDED.target_component,
                    doc_category = EXCLUDED.doc_category,
                    rev_version = EXCLUDED.rev_version,
                    effective_status = EXCLUDED.effective_status,
                    source_url = EXCLUDED.source_url,
                    license_note = EXCLUDED.license_note
                """,
                (
                    doc.doc_id,
                    doc.target_component,
                    doc.doc_category,
                    doc.rev_version,
                    doc.effective_status,
                    doc.source_url,
                    doc.license_note,
                ),
            )

        for row in chunk_rows:
            await conn.execute(
                """
                INSERT INTO doc_chunks (
                    chunk_id, doc_id, target_component, rev_version, doc_category,
                    page_num, section_ref, content, embedding, embedder_id
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::vector, %s)
                ON CONFLICT (chunk_id) DO UPDATE SET
                    doc_id = EXCLUDED.doc_id,
                    target_component = EXCLUDED.target_component,
                    rev_version = EXCLUDED.rev_version,
                    doc_category = EXCLUDED.doc_category,
                    page_num = EXCLUDED.page_num,
                    section_ref = EXCLUDED.section_ref,
                    content = EXCLUDED.content,
                    embedding = EXCLUDED.embedding,
                    embedder_id = EXCLUDED.embedder_id
                """,
                row,
            )

    return SeedLoadResult(docs=len(data.docs), chunks=len(data.chunks))
