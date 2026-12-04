"""Version-isolated hybrid retrieval for the RD gate platform."""

from __future__ import annotations

from services.rd_gate.retrieval.embedding import EMBEDDING_DIM, hash_embedding

__all__ = ["EMBEDDING_DIM", "hash_embedding"]
