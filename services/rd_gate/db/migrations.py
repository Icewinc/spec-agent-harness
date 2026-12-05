"""Hand-written, idempotent PostgreSQL migrations for the RD gate platform.

The schema lives in ``schema.sql`` and is applied as one versioned migration
recorded in ``schema_migrations``. Run directly to create the database (unless
``--no-create-database``), apply pending migrations and optionally load seeds::

    uv run python -m services.rd_gate.db.migrations --seed
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from importlib.resources import files
from typing import Any

from psycopg import AsyncClientCursor, AsyncConnection, sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from services.rd_gate.config import get_database_url
from services.rd_gate.retrieval.embedding import Embedder, get_embedder
from services.rd_gate.seeds import SeedLoadResult, load_seeds

_SCHEMA_MIGRATIONS_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


@dataclass(frozen=True, slots=True)
class Migration:
    """A single named, idempotent schema migration."""

    version: str
    sql_text: str


# 0002 allows any embedding dimension so CI (384-d hash) and local (1024-d
# bge-m3) can share a column without a type clash. The embedder id is persisted
# per row; a reload under a different embedder purges the others, so two vector
# spaces never mix within one table.
_MIGRATION_0002 = """
ALTER TABLE doc_chunks
    ALTER COLUMN embedding TYPE vector USING embedding::vector;

ALTER TABLE doc_chunks
    ADD COLUMN IF NOT EXISTS embedder_id TEXT NOT NULL DEFAULT 'hash-v1';
"""


def migrations() -> tuple[Migration, ...]:
    """Return the ordered migration list."""
    schema_sql = (
        files("services.rd_gate.db").joinpath("schema.sql").read_text(encoding="utf-8")
    )
    return (
        Migration(version="0001_initial_schema", sql_text=schema_sql),
        Migration(
            version="0002_unbounded_vector_and_embedder", sql_text=_MIGRATION_0002
        ),
    )


async def apply_migrations(conn: AsyncConnection[Any]) -> list[str]:
    """Apply pending migrations and return the versions applied by this call.

    The function owns its transaction: it commits before returning when the
    caller's connection is not already inside an explicit transaction, so a
    pooled (non-autocommit) connection cannot silently roll the schema back.
    """
    newly_applied: list[str] = []
    async with conn.transaction():
        await conn.execute(_SCHEMA_MIGRATIONS_DDL)
        rows = await (
            await conn.execute("SELECT version FROM schema_migrations")
        ).fetchall()
        applied = {row[0] for row in rows}

        for migration in migrations():
            if migration.version in applied:
                continue
            cursor = AsyncClientCursor(conn)
            try:
                await cursor.execute(migration.sql_text)
            finally:
                await cursor.close()
            await conn.execute(
                "INSERT INTO schema_migrations (version) VALUES (%s)",
                (migration.version,),
            )
            newly_applied.append(migration.version)
    return newly_applied


def _conninfo_params(database_url: str) -> dict[str, str]:
    return {
        key: str(value)
        for key, value in conninfo_to_dict(database_url).items()
        if value is not None
    }


async def ensure_database(database_url: str) -> bool:
    """Create the database named in ``database_url`` when it is missing."""
    params = _conninfo_params(database_url)
    dbname = params.get("dbname", "")
    if not dbname:
        raise ValueError("database URL must include a database name")

    maintenance_url = make_conninfo(**{**params, "dbname": "postgres"})

    async with await AsyncConnection.connect(maintenance_url, autocommit=True) as conn:
        exists = await (
            await conn.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (dbname,)
            )
        ).fetchone()
        if exists is not None:
            return False
        await conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(dbname)))
        return True


def _redact_database_url(database_url: str) -> str:
    params = _conninfo_params(database_url)
    if "password" in params:
        params["password"] = "***"
    return make_conninfo(**params)


async def _migrate_and_seed(
    database_url: str, seed: bool, *, embedder: Embedder | None = None
) -> tuple[list[str], SeedLoadResult | None]:
    # Deliberately not autocommit: the migration and seed helpers own their
    # transactions and must persist through a normal pooled-style connection.
    async with await AsyncConnection.connect(database_url) as conn:
        applied = await apply_migrations(conn)
        seed_result = await load_seeds(conn, embedder=embedder) if seed else None
    return applied, seed_result


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Apply RD gate PostgreSQL migrations.")
    parser.add_argument(
        "--database-url", default=None, help="Override RD_GATE_DATABASE_URL."
    )
    parser.add_argument(
        "--seed", action="store_true", help="Load the versioned seed corpus."
    )
    parser.add_argument(
        "--no-create-database",
        action="store_true",
        help="Require the target database to exist already.",
    )
    parser.add_argument(
        "--embedder",
        choices=["hash", "ollama"],
        default=None,
        help="Override RD_GATE_EMBEDDER when seeding (hash default in CI).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    database_url: str = args.database_url or get_database_url()
    safe_url = _redact_database_url(database_url)

    created = False
    if not args.no_create_database:
        created = asyncio.run(ensure_database(database_url))

    if args.embedder:
        os.environ["RD_GATE_EMBEDDER"] = args.embedder

    applied, seed_result = asyncio.run(
        _migrate_and_seed(database_url, bool(args.seed), embedder=get_embedder())
    )

    if created:
        print(f"Created database at {safe_url}")
    print(f"Applied migrations: {', '.join(applied) if applied else 'none'}")
    if seed_result is not None:
        print(
            f"Loaded seed documents: {seed_result.docs}; chunks: {seed_result.chunks}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
