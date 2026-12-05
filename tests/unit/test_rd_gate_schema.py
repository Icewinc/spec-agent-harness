"""Schema, migration and seed-loader checks for the RD gate platform.

The PostgreSQL smoke tests run against ``RD_GATE_TEST_DATABASE_URL`` and use a
throwaway schema per test, so an existing development database is never
mutated. When the variable is unset, the database tests skip cleanly while the
pure seed/embedding checks still run.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

import pytest

from services.rd_gate.seeds import (
    EMBEDDING_DIM,
    SeedPayload,
    hash_embedding,
    load_seed_payload,
    load_seeds,
)

if TYPE_CHECKING:
    from psycopg import AsyncConnection

DATABASE_URL = os.environ.get("RD_GATE_TEST_DATABASE_URL", "").strip()

requires_database = pytest.mark.skipif(
    not DATABASE_URL,
    reason="RD_GATE_TEST_DATABASE_URL is not set",
)

CORE_TABLES = {
    "controlled_docs",
    "doc_chunks",
    "diagnose_jobs",
    "job_events",
    "review_decisions",
    "golden_cases",
}


async def _run_in_temporary_schema(
    action: Callable[[AsyncConnection[Any]], Awaitable[None]],
) -> None:
    psycopg = pytest.importorskip("psycopg")
    psycopg_sql = pytest.importorskip("psycopg.sql")
    from services.rd_gate.db.migrations import apply_migrations

    schema = f"rd_gate_test_{uuid.uuid4().hex[:12]}"
    conn = await psycopg.AsyncConnection.connect(DATABASE_URL, autocommit=True)
    try:
        await conn.execute(
            psycopg_sql.SQL("CREATE SCHEMA {}").format(psycopg_sql.Identifier(schema))
        )
        await conn.execute(
            psycopg_sql.SQL("SET search_path TO {}, public").format(
                psycopg_sql.Identifier(schema)
            )
        )
        await apply_migrations(conn)
        await action(conn)
    finally:
        await conn.execute(
            psycopg_sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                psycopg_sql.Identifier(schema)
            )
        )
        await conn.close()


def _run(action: Callable[[AsyncConnection[Any]], Awaitable[None]]) -> None:
    asyncio.run(_run_in_temporary_schema(action))


def test_seed_payload_is_consistent_and_has_version_pairs() -> None:
    payload = load_seed_payload()

    doc_ids = {doc.doc_id for doc in payload.docs}
    assert len(doc_ids) == len(payload.docs), "duplicate doc_id in seed payload"
    assert {chunk.doc_id for chunk in payload.chunks} <= doc_ids, (
        "chunk references an unknown doc"
    )
    assert payload.chunks, "seed payload must contain chunks"
    assert all(chunk.page_num > 0 for chunk in payload.chunks)

    statuses_by_component: dict[str, set[str]] = {}
    for doc in payload.docs:
        statuses_by_component.setdefault(doc.target_component, set()).add(
            doc.effective_status
        )

    paired = [
        component
        for component, statuses in statuses_by_component.items()
        if len(statuses) == 2
    ]
    assert paired, "at least one target component needs active and superseded documents"


def test_hash_embedding_is_deterministic_and_normalized() -> None:
    first = hash_embedding("ESP32 live lock interrupt watchdog")
    second = hash_embedding("ESP32 live lock interrupt watchdog")
    other = hash_embedding("LM5146 synchronous buck controller")

    assert len(first) == EMBEDDING_DIM
    assert first == second
    assert first != other
    norm = sum(value * value for value in first) ** 0.5
    assert norm == pytest.approx(1.0)


@requires_database
def test_migrations_create_six_tables_with_unbounded_vector() -> None:
    async def check(conn: AsyncConnection[Any]) -> None:
        rows = await (
            await conn.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()"
            )
        ).fetchall()
        tables = {row[0] for row in rows}
        assert CORE_TABLES | {"schema_migrations"} == tables

        embedding_type = await (
            await conn.execute(
                """
                SELECT format_type(attribute.atttypid, attribute.atttypmod)
                FROM pg_attribute AS attribute
                JOIN pg_class AS relation ON relation.oid = attribute.attrelid
                JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
                WHERE relation.relname = 'doc_chunks'
                  AND attribute.attname = 'embedding'
                  AND namespace.nspname = current_schema()
                """
            )
        ).fetchone()
        assert embedding_type is not None
        # 0002 drops the fixed dimension so CI (384) and local bge-m3 (1024) can
        # share the column without a type clash.
        assert embedding_type[0] == "vector"

        columns = await (
            await conn.execute(
                """
                SELECT attribute.attname
                FROM pg_attribute AS attribute
                JOIN pg_class AS relation ON relation.oid = attribute.attrelid
                JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
                WHERE relation.relname = 'doc_chunks'
                  AND namespace.nspname = current_schema()
                """
            )
        ).fetchall()
        assert "embedder_id" in {row[0] for row in columns}

        applied = await (
            await conn.execute("SELECT version FROM schema_migrations ORDER BY version")
        ).fetchall()
        assert [row[0] for row in applied] == [
            "0001_initial_schema",
            "0002_unbounded_vector_and_embedder",
        ]

        invalid_pages = await (
            await conn.execute("SELECT count(*) FROM doc_chunks WHERE page_num <= 0")
        ).fetchone()
        assert invalid_pages is not None
        assert invalid_pages[0] == 0

    _run(check)


@requires_database
def test_seed_loading_is_idempotent_and_version_isolated() -> None:
    payload: SeedPayload = load_seed_payload()

    async def check(conn: AsyncConnection[Any]) -> None:
        first = await load_seeds(conn)
        assert first.docs == len(payload.docs)
        assert first.chunks == len(payload.chunks)

        counts = await (
            await conn.execute(
                "SELECT (SELECT count(*) FROM controlled_docs), (SELECT count(*) FROM doc_chunks)"
            )
        ).fetchone()
        assert counts is not None
        assert counts == (len(payload.docs), len(payload.chunks))

        second = await load_seeds(conn)
        assert second == first
        counts_after_reload = await (
            await conn.execute(
                "SELECT (SELECT count(*) FROM controlled_docs), (SELECT count(*) FROM doc_chunks)"
            )
        ).fetchone()
        assert counts_after_reload == counts

        pairs = await (
            await conn.execute(
                """
                SELECT target_component
                FROM controlled_docs
                GROUP BY target_component
                HAVING count(*) FILTER (WHERE effective_status = 'active') > 0
                   AND count(*) FILTER (WHERE effective_status = 'superseded') > 0
                """
            )
        ).fetchall()
        assert pairs, "seeded data must exercise active/superseded version isolation"

        dimension_mismatch = await (
            await conn.execute(
                "SELECT count(*) FROM doc_chunks WHERE vector_dims(embedding) <> %s",
                (EMBEDDING_DIM,),
            )
        ).fetchone()
        assert dimension_mismatch is not None
        assert dimension_mismatch[0] == 0

        orphan_chunks = await (
            await conn.execute(
                """
                SELECT count(*)
                FROM doc_chunks AS chunk
                LEFT JOIN controlled_docs AS doc ON doc.doc_id = chunk.doc_id
                WHERE doc.doc_id IS NULL
                """
            )
        ).fetchone()
        assert orphan_chunks is not None
        assert orphan_chunks[0] == 0

    _run(check)


@requires_database
def test_schema_constraints_reject_invalid_chunks() -> None:
    psycopg = pytest.importorskip("psycopg")

    async def check(conn: AsyncConnection[Any]) -> None:
        await load_seeds(conn)

        insert = """
            INSERT INTO doc_chunks (
                chunk_id, doc_id, target_component, rev_version, doc_category,
                page_num, section_ref, content, embedding
            )
            SELECT %s, doc_id, target_component, rev_version,
                   %s, %s, 'test', 'test', embedding
            FROM doc_chunks
            LIMIT 1
        """

        with pytest.raises(psycopg.errors.CheckViolation):
            await conn.execute(insert, ("bad-page", "datasheet", 0))
        with pytest.raises(psycopg.errors.CheckViolation):
            await conn.execute(insert, ("bad-category", "not-a-category", 1))
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            await conn.execute(
                """
                INSERT INTO doc_chunks (
                    chunk_id, doc_id, target_component, rev_version, doc_category,
                    page_num, section_ref, content, embedding
                )
                SELECT 'bad-doc', 'missing-doc', target_component, rev_version,
                       doc_category, page_num, 'test', 'test', embedding
                FROM doc_chunks
                LIMIT 1
                """
            )

    _run(check)


@requires_database
def test_database_bootstrap_commits_on_non_autocommit_connection() -> None:
    psycopg = pytest.importorskip("psycopg")
    psycopg_sql = pytest.importorskip("psycopg.sql")
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    from services.rd_gate.db.migrations import apply_migrations, ensure_database

    params = {
        key: str(value)
        for key, value in conninfo_to_dict(DATABASE_URL).items()
        if value is not None
    }
    dbname = f"rd_gate_boot_{uuid.uuid4().hex[:12]}"
    database_url = make_conninfo(**{**params, "dbname": dbname})
    maintenance_url = make_conninfo(**{**params, "dbname": "postgres"})

    async def scenario() -> None:
        try:
            assert await ensure_database(database_url) is True
            assert await ensure_database(database_url) is False

            # Deliberately no context manager/commit: closing a non-autocommit
            # connection must not be what makes the schema and seeds persist.
            conn = await psycopg.AsyncConnection.connect(database_url)
            try:
                assert await apply_migrations(conn) == [
                    "0001_initial_schema",
                    "0002_unbounded_vector_and_embedder",
                ]
                seed_result = await load_seeds(conn)
            finally:
                await conn.close()

            async with await psycopg.AsyncConnection.connect(
                database_url, autocommit=True
            ) as conn:
                counts = await (
                    await conn.execute(
                        "SELECT (SELECT count(*) FROM controlled_docs), "
                        "(SELECT count(*) FROM doc_chunks)"
                    )
                ).fetchone()
                assert counts == (seed_result.docs, seed_result.chunks)
        finally:
            async with await psycopg.AsyncConnection.connect(
                maintenance_url, autocommit=True
            ) as conn:
                await conn.execute(
                    psycopg_sql.SQL("DROP DATABASE IF EXISTS {}").format(
                        psycopg_sql.Identifier(dbname)
                    )
                )

    asyncio.run(scenario())
