"""PostgreSQL persistence for the RD gate API.

Every statement is parameterised and read or write is explicit; there is no
query builder that could turn model input into SQL. The ``diagnose_jobs`` row
owns lifecycle state, ``job_events`` is an append-only trail, and
``review_decisions`` records human sign-off **without** touching the machine
``gate_decision`` or ``result_payload``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from typing import Any

import psycopg
import psycopg.sql as pgsql
from psycopg import AsyncConnection

from services.rd_gate.workflows.state_machine import TERMINAL_STATES, JobState


class JobRepository:
    """Persistence for diagnosis jobs, their event trail and human reviews."""

    def __init__(self, *, database_url: str, search_path: str = "") -> None:
        self._database_url = database_url
        self._search_path = search_path

    async def connect(self) -> AsyncConnection[Any]:
        """Open a connection, optionally pinned to a schema for tests."""
        conn = await AsyncConnection.connect(self._database_url, autocommit=True)
        if self._search_path:
            await conn.execute(
                pgsql.SQL("SET search_path TO {}, public").format(
                    pgsql.Identifier(self._search_path)
                )
            )
        return conn

    async def find_by_idempotency_key(
        self, conn: AsyncConnection[Any], key: str
    ) -> dict[str, Any] | None:
        """Return the existing job's request fields for an idempotency key.

        Every field that identifies the request is returned so the caller can
        reject a key reused with any different value, not just a different
        payload.
        """
        row = await (
            await conn.execute(
                """
                SELECT job_id::text, job_type, target_component, rev_version,
                       input_payload
                FROM diagnose_jobs WHERE idempotency_key = %s
                """,
                (key,),
            )
        ).fetchone()
        if row is None:
            return None
        return {
            "job_id": str(row[0]),
            "job_type": str(row[1]),
            "target_component": str(row[2]),
            "rev_version": str(row[3]),
            "input_payload": _as_dict(row[4]),
        }

    async def create_job(
        self,
        conn: AsyncConnection[Any],
        *,
        idempotency_key: str,
        job_type: str,
        target_component: str,
        rev_version: str,
        input_payload: dict[str, Any],
    ) -> str:
        """Insert a new job in ``INIT`` and return its id."""
        job_id = uuid.uuid4()
        await conn.execute(
            """
            INSERT INTO diagnose_jobs (
                job_id, idempotency_key, job_type, target_component,
                rev_version, input_payload, current_state
            ) VALUES (%s, %s, %s, %s, %s, %s, 'INIT')
            """,
            (
                job_id,
                idempotency_key,
                job_type,
                target_component,
                rev_version,
                json.dumps(input_payload),
            ),
        )
        return str(job_id)

    async def append_event(
        self,
        conn: AsyncConnection[Any],
        *,
        job_id: str,
        step_name: str,
        event_type: str,
        payload: dict[str, Any],
    ) -> int:
        """Append one immutable event and return its id."""
        row = await (
            await conn.execute(
                """
                INSERT INTO job_events (job_id, step_name, event_type, payload)
                VALUES (%s, %s, %s, %s) RETURNING event_id
                """,
                (job_id, step_name, event_type, json.dumps(payload)),
            )
        ).fetchone()
        assert row is not None
        return int(row[0])

    async def update_state(
        self, conn: AsyncConnection[Any], *, job_id: str, state: JobState
    ) -> None:
        await conn.execute(
            "UPDATE diagnose_jobs SET current_state = %s, updated_at = now() "
            "WHERE job_id = %s",
            (state.value, job_id),
        )

    async def complete_job(
        self,
        conn: AsyncConnection[Any],
        *,
        job_id: str,
        gate_decision: str,
        result_payload: dict[str, Any],
    ) -> None:
        """Lock the machine verdict and finish the job."""
        await conn.execute(
            """
            UPDATE diagnose_jobs
            SET current_state = 'COMPLETED', gate_decision = %s,
                result_payload = %s, updated_at = now()
            WHERE job_id = %s
            """,
            (gate_decision, json.dumps(result_payload), job_id),
        )

    async def fail_job(
        self, conn: AsyncConnection[Any], *, job_id: str, reason: str
    ) -> None:
        await conn.execute(
            "UPDATE diagnose_jobs SET current_state = 'FAILED', updated_at = now() "
            "WHERE job_id = %s",
            (job_id,),
        )
        await self.append_event(
            conn,
            job_id=job_id,
            step_name="workflow",
            event_type="error",
            payload={"reason": reason},
        )

    async def claim_unfinished(
        self, conn: AsyncConnection[Any], *, limit: int = 10
    ) -> list[tuple[str, str, str, str, dict[str, Any]]]:
        """Claim non-terminal jobs for resume, locking rows against re-entry.

        ``FOR UPDATE SKIP LOCKED`` lets a second worker skip rows already held
        instead of blocking, so two workers cannot execute the same job.
        """
        terminal = [state.value for state in TERMINAL_STATES]
        rows = await (
            await conn.execute(
                """
                SELECT job_id::text, job_type, target_component, rev_version,
                       input_payload
                FROM diagnose_jobs
                WHERE current_state <> ALL(%s)
                ORDER BY created_at
                LIMIT %s
                FOR UPDATE SKIP LOCKED
                """,
                (terminal, limit),
            )
        ).fetchall()
        return [
            (str(row[0]), str(row[1]), str(row[2]), str(row[3]), _as_dict(row[4]))
            for row in rows
        ]

    async def get_job(
        self, conn: AsyncConnection[Any], job_id: str
    ) -> dict[str, Any] | None:
        row = await (
            await conn.execute(
                """
                SELECT job_id::text, job_type, target_component, rev_version,
                       current_state, gate_decision, final_human_decision,
                       result_payload, input_payload
                FROM diagnose_jobs WHERE job_id = %s
                """,
                (job_id,),
            )
        ).fetchone()
        if row is None:
            return None
        return {
            "job_id": str(row[0]),
            "job_type": str(row[1]),
            "target_component": str(row[2]),
            "rev_version": str(row[3]),
            "current_state": str(row[4]),
            "gate_decision": str(row[5]),
            "final_human_decision": None if row[6] is None else str(row[6]),
            "result_payload": None if row[7] is None else _as_dict(row[7]),
            "input_payload": _as_dict(row[8]),
        }

    async def get_events(
        self, conn: AsyncConnection[Any], job_id: str, *, after_event_id: int = 0
    ) -> list[dict[str, Any]]:
        rows = await (
            await conn.execute(
                """
                SELECT event_id, step_name, event_type, payload, created_at
                FROM job_events
                WHERE job_id = %s AND event_id > %s
                ORDER BY event_id
                """,
                (job_id, after_event_id),
            )
        ).fetchall()
        return [
            {
                "event_id": int(row[0]),
                "step_name": str(row[1]),
                "event_type": str(row[2]),
                "payload": _as_dict(row[3]),
                "created_at": row[4].isoformat(),
            }
            for row in rows
        ]

    async def record_review(
        self,
        conn: AsyncConnection[Any],
        *,
        job_id: str,
        reviewer: str,
        decision: str,
        correction_notes: str,
        promote_to_golden: bool,
        scenario_type: str | None,
        expected_decision: str | None,
        expected_citations: Sequence[dict[str, Any]],
        input_payload: dict[str, Any],
    ) -> tuple[str, str | None]:
        """Record a human decision without touching the machine verdict.

        Only ``review_decisions``, ``final_human_decision`` and the optional
        ``golden_cases`` row are written. The original ``gate_decision`` and
        ``result_payload`` stay untouched so the machine answer remains
        auditable.
        """
        review_id = uuid.uuid4()
        golden_id: str | None = None

        async with conn.transaction():
            await conn.execute(
                """
                INSERT INTO review_decisions (
                    review_id, job_id, reviewer, decision, correction_notes,
                    promoted_to_golden
                ) VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    review_id,
                    job_id,
                    reviewer,
                    decision,
                    correction_notes,
                    promote_to_golden,
                ),
            )
            await conn.execute(
                "UPDATE diagnose_jobs SET final_human_decision = %s, "
                "updated_at = now() WHERE job_id = %s",
                (decision, job_id),
            )
            if promote_to_golden and scenario_type is not None:
                golden_id = str(uuid.uuid4())
                await conn.execute(
                    """
                    INSERT INTO golden_cases (
                        case_id, source_job_id, scenario_type, input_payload,
                        expected_decision, expected_citations
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        uuid.UUID(golden_id),
                        job_id,
                        scenario_type,
                        json.dumps(input_payload),
                        expected_decision or "NEEDS_REVIEW",
                        json.dumps(list(expected_citations)),
                    ),
                )

        return str(review_id), golden_id

    async def ping(self, conn: AsyncConnection[Any]) -> bool:
        row = await (await conn.execute("SELECT 1")).fetchone()
        return row is not None


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        parsed: Any = json.loads(value)
        return parsed if isinstance(parsed, dict) else {}
    return {}


__all__ = ["JobRepository", "psycopg"]
