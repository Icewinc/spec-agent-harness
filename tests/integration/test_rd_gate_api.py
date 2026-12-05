"""FastAPI integration tests against a real PostgreSQL database.

Every test runs against ``RD_GATE_TEST_DATABASE_URL`` inside a throwaway schema
so a development database is never mutated. Without the variable the module
skips cleanly.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest

DATABASE_URL = os.environ.get("RD_GATE_TEST_DATABASE_URL", "").strip()

requires_database = pytest.mark.skipif(
    not DATABASE_URL,
    reason="RD_GATE_TEST_DATABASE_URL is not set",
)

pytestmark = requires_database


def _schema_name() -> str:
    return f"rd_gate_api_{uuid.uuid4().hex[:12]}"


async def _prepare(schema: str) -> None:
    import psycopg
    import psycopg.sql as pgsql

    from services.rd_gate.db.migrations import apply_migrations
    from services.rd_gate.seeds import load_seeds

    conn = await psycopg.AsyncConnection.connect(DATABASE_URL, autocommit=True)
    try:
        await conn.execute(
            pgsql.SQL("CREATE SCHEMA {}").format(pgsql.Identifier(schema))
        )
        await conn.execute(
            pgsql.SQL("SET search_path TO {}, public").format(pgsql.Identifier(schema))
        )
        await apply_migrations(conn)
        await load_seeds(conn)
    finally:
        await conn.close()


async def _drop(schema: str) -> None:
    import psycopg
    import psycopg.sql as pgsql

    conn = await psycopg.AsyncConnection.connect(DATABASE_URL, autocommit=True)
    try:
        await conn.execute(
            pgsql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                pgsql.Identifier(schema)
            )
        )
    finally:
        await conn.close()


@pytest.fixture
def schema() -> Iterator[str]:
    name = _schema_name()
    asyncio.run(_prepare(name))
    try:
        yield name
    finally:
        asyncio.run(_drop(name))


@pytest.fixture
def client(schema: str) -> Iterator[Any]:
    from fastapi.testclient import TestClient

    from services.rd_gate.api.app import build_app

    app = build_app(
        database_url=DATABASE_URL,
        search_path=schema,
        api_key="",
        cors_origins=[],
    )
    with TestClient(app) as test_client:
        yield test_client


def _await_terminal(client: Any, job_id: str, timeout: float = 10.0) -> dict[str, Any]:
    """Poll until the background worker finishes the job."""
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(f"/api/v1/jobs/{job_id}").json()
        if body["current_state"] in {"COMPLETED", "FAILED"}:
            return body
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not reach a terminal state in {timeout}s")


def _job_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "idempotency_key": "key-001",
        "job_type": "esp32_panic",
        "target_component": "ESP32",
        "rev_version": "v3.1",
        "input_payload": {
            "raw_log": (
                "Guru Meditation Error: Core 0 panic'ed (StoreProhibited). "
                "Exception was unhandled.\n"
                "Core 0 register dump:\n"
                "PC      : 0x400e14ed  EXCCAUSE: 0x0000001d\n"
                "EXCVADDR: 0x00000000\n\n"
                "Backtrace: 0x400e14ed:0x3ffb5030\n"
            ),
            "chip_rev": "v3.0",
            "idf_version": "v4.4.6",
            "release_action": False,
        },
    }
    payload.update(overrides)
    return payload


def test_healthz_reports_database_connectivity(client: Any) -> None:
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json()["database"] == "ok"


def test_create_job_returns_a_job_id_and_state(client: Any) -> None:
    response = client.post("/api/v1/jobs", json=_job_payload())

    assert response.status_code in (200, 201)
    body = response.json()
    assert body["job_id"]
    # Execution is asynchronous, so the response usually carries INIT; it may
    # already be COMPLETED if the worker won the race.
    assert body["current_state"] in {"INIT", "PARSE_INPUT", "COMPLETED"}
    assert body["gate_decision"] in {"PASS", "NEEDS_REVIEW", "FALLBACK", "PENDING"}


def test_same_key_same_payload_is_idempotent(client: Any) -> None:
    first = client.post("/api/v1/jobs", json=_job_payload())
    second = client.post("/api/v1/jobs", json=_job_payload())

    assert first.status_code in (200, 201)
    assert second.status_code in (200, 201)
    assert first.json()["job_id"] == second.json()["job_id"]


def test_same_key_different_payload_conflicts(client: Any) -> None:
    client.post("/api/v1/jobs", json=_job_payload())
    changed = _job_payload(
        input_payload={
            "raw_log": "different log",
            "chip_rev": "v3.0",
            "idf_version": "v4.4.6",
            "release_action": False,
        }
    )

    response = client.post("/api/v1/jobs", json=changed)

    assert response.status_code == 409


def test_get_job_returns_state_and_events(client: Any) -> None:
    created = client.post("/api/v1/jobs", json=_job_payload())
    job_id = created.json()["job_id"]

    response = client.get(f"/api/v1/jobs/{job_id}")

    assert response.status_code == 200
    body = response.json()
    assert body["job_id"] == job_id
    assert "current_state" in body
    assert "gate_decision" in body
    assert isinstance(body["events"], list)


def test_get_unknown_job_returns_404(client: Any) -> None:
    response = client.get(f"/api/v1/jobs/{uuid.uuid4()}")

    assert response.status_code == 404


def test_job_runs_to_completion_with_events(client: Any) -> None:
    created = client.post("/api/v1/jobs", json=_job_payload())
    job_id = created.json()["job_id"]

    body = _await_terminal(client, job_id)

    assert body["current_state"] == "COMPLETED"
    assert body["gate_decision"] in {"PASS", "NEEDS_REVIEW", "FALLBACK"}
    assert body["events"], "the run must persist an event trail"


def test_sse_streams_job_events(client: Any) -> None:
    created = client.post("/api/v1/jobs", json=_job_payload())
    job_id = created.json()["job_id"]

    with client.stream("GET", f"/api/v1/jobs/{job_id}/events") as response:
        assert response.status_code == 200
        body = "".join(response.iter_text())

    assert "event_id" in body or "data:" in body


def test_sse_resumes_after_last_event_id(client: Any) -> None:
    created = client.post("/api/v1/jobs", json=_job_payload())
    job_id = created.json()["job_id"]
    events = _await_terminal(client, job_id)["events"]
    assert len(events) >= 2, "need at least two events to test resumption"
    resume_from = events[0]["event_id"]

    with client.stream(
        "GET",
        f"/api/v1/jobs/{job_id}/events",
        headers={"Last-Event-ID": str(resume_from)},
    ) as response:
        body = "".join(response.iter_text())

    delivered = [
        json.loads(line.removeprefix("data: "))
        for line in body.splitlines()
        if line.startswith("data: ")
    ]
    replayed_ids = [item["event_id"] for item in delivered if "event_id" in item]

    assert resume_from not in replayed_ids, (
        "resumption must not repeat delivered events"
    )
    assert replayed_ids, "resumption must deliver the remaining events"


def test_sse_after_event_id_query_parameter_resumes(client: Any) -> None:
    created = client.post("/api/v1/jobs", json=_job_payload())
    job_id = created.json()["job_id"]
    events = _await_terminal(client, job_id)["events"]
    resume_from = events[0]["event_id"]

    with client.stream(
        "GET", f"/api/v1/jobs/{job_id}/events?after_event_id={resume_from}"
    ) as response:
        body = "".join(response.iter_text())

    assert "data:" in body


def test_review_records_decision_without_overwriting_gate_decision(
    client: Any,
) -> None:
    created = client.post("/api/v1/jobs", json=_job_payload())
    job_id = created.json()["job_id"]
    before = _await_terminal(client, job_id)

    response = client.post(
        f"/api/v1/jobs/{job_id}/review",
        json={
            "reviewer": "alice",
            "decision": "APPROVED",
            "correction_notes": "confirmed against errata",
            "promote_to_golden": False,
        },
    )

    assert response.status_code in (200, 201)
    after = _await_terminal(client, job_id)
    assert after["gate_decision"] == before["gate_decision"], (
        "human review must never rewrite the machine gate decision"
    )
    assert after["result_payload"] == before["result_payload"], (
        "human review must never rewrite the machine result payload"
    )
    assert after["final_human_decision"] == "APPROVED"
    assert after["current_state"] == before["current_state"]


def test_review_can_promote_to_golden_case(client: Any, schema: str) -> None:
    created = client.post("/api/v1/jobs", json=_job_payload())
    job_id = created.json()["job_id"]
    _await_terminal(client, job_id)

    response = client.post(
        f"/api/v1/jobs/{job_id}/review",
        json={
            "reviewer": "bob",
            "decision": "PATCHED",
            "correction_notes": "fix the backtrace",
            "promote_to_golden": True,
            "scenario_type": "errata_hit",
        },
    )

    assert response.status_code in (200, 201)
    body = response.json()
    assert body["golden_case_id"]


def test_review_unknown_job_returns_404(client: Any) -> None:
    response = client.post(
        f"/api/v1/jobs/{uuid.uuid4()}/review",
        json={
            "reviewer": "alice",
            "decision": "APPROVED",
            "correction_notes": "",
            "promote_to_golden": False,
        },
    )

    assert response.status_code == 404


def test_api_key_is_enforced_on_write_endpoints(schema: str) -> None:
    from fastapi.testclient import TestClient

    from services.rd_gate.api.app import build_app

    app = build_app(
        database_url=DATABASE_URL,
        search_path=schema,
        api_key="secret-key",
        cors_origins=[],
    )
    with TestClient(app) as guarded:
        missing = guarded.post("/api/v1/jobs", json=_job_payload())
        wrong = guarded.post(
            "/api/v1/jobs", json=_job_payload(), headers={"X-API-Key": "nope"}
        )
        allowed = guarded.post(
            "/api/v1/jobs", json=_job_payload(), headers={"X-API-Key": "secret-key"}
        )

    assert missing.status_code == 401
    assert wrong.status_code == 401
    assert allowed.status_code in (200, 201)


def test_read_endpoints_stay_open_without_api_key(schema: str) -> None:
    from fastapi.testclient import TestClient

    from services.rd_gate.api.app import build_app

    app = build_app(
        database_url=DATABASE_URL,
        search_path=schema,
        api_key="secret-key",
        cors_origins=[],
    )
    with TestClient(app) as guarded:
        response = guarded.get("/healthz")

    assert response.status_code == 200


def test_cors_origins_are_configurable(schema: str) -> None:
    from fastapi.testclient import TestClient

    from services.rd_gate.api.app import build_app

    app = build_app(
        database_url=DATABASE_URL,
        search_path=schema,
        api_key="",
        cors_origins=["https://example.test"],
    )
    with TestClient(app) as test_client:
        response = test_client.options(
            "/api/v1/jobs",
            headers={
                "Origin": "https://example.test",
                "Access-Control-Request-Method": "POST",
            },
        )

    assert response.headers.get("access-control-allow-origin") == (
        "https://example.test"
    )


def test_invalid_job_type_is_rejected(client: Any) -> None:
    response = client.post("/api/v1/jobs", json=_job_payload(job_type="not-a-type"))

    assert response.status_code == 422


def test_blank_idempotency_key_is_rejected(client: Any) -> None:
    response = client.post("/api/v1/jobs", json=_job_payload(idempotency_key="   "))

    assert response.status_code == 422


def test_dvt_job_reaches_a_decision(client: Any) -> None:
    payload = _job_payload(
        idempotency_key="key-dvt",
        job_type="smps_dvt_release",
        target_component="LM5146",
        rev_version="Rev A",
        input_payload={
            "measurements": {
                "pwm_freq_khz": 100.0,
                "dead_time_ns": 150.0,
                "adc_vout_offset_mv": 3.2,
                "output_ripple_mvpp": 62.0,
                "full_load_efficiency_pct": 93.2,
                "load_regulation_pct": 0.35,
                "transient_overshoot_pct": 2.4,
                "ocp_trip_pct": 120.0,
                "mosfet_temp_rise_c": 37.5,
                "hipot_leakage_ma": 0.28,
            },
            "spec_rev": "STM32-SMPS-24V300W-DVT-1.0",
            "release_action": True,
        },
    )

    created = client.post("/api/v1/jobs", json=payload)
    job_id = created.json()["job_id"]
    body = _await_terminal(client, job_id)

    assert body["current_state"] == "COMPLETED"
    assert body["gate_decision"] == "NEEDS_REVIEW", (
        "a release action must force human sign-off"
    )


def test_dvt_hard_red_line_falls_back(client: Any) -> None:
    payload = _job_payload(
        idempotency_key="key-dvt-hard",
        job_type="smps_dvt_release",
        target_component="LM5146",
        rev_version="Rev A",
        input_payload={
            "measurements": {
                "pwm_freq_khz": 100.0,
                "dead_time_ns": 90.0,
                "adc_vout_offset_mv": 3.2,
                "output_ripple_mvpp": 62.0,
                "full_load_efficiency_pct": 93.2,
                "load_regulation_pct": 0.35,
                "transient_overshoot_pct": 2.4,
                "ocp_trip_pct": 120.0,
                "mosfet_temp_rise_c": 37.5,
                "hipot_leakage_ma": 0.28,
            },
            "spec_rev": "STM32-SMPS-24V300W-DVT-1.0",
            "release_action": True,
        },
    )

    created = client.post("/api/v1/jobs", json=payload)
    job_id = created.json()["job_id"]
    body = _await_terminal(client, job_id)

    assert body["gate_decision"] == "FALLBACK"
    assert body["result_payload"]["fast_path"] is True


def test_incomplete_panic_log_falls_back(client: Any) -> None:
    payload = _job_payload(
        idempotency_key="key-incomplete",
        input_payload={
            "raw_log": "Guru Meditation Error: Core 0 panic'ed (StoreProhibited).\n",
            "chip_rev": "v3.0",
            "idf_version": "v4.4.6",
            "release_action": False,
        },
    )

    created = client.post("/api/v1/jobs", json=payload)
    job_id = created.json()["job_id"]
    body = _await_terminal(client, job_id)

    assert body["gate_decision"] == "FALLBACK"


def test_unknown_component_version_falls_back(client: Any) -> None:
    payload = _job_payload(
        idempotency_key="key-unknown",
        target_component="ESP32",
        rev_version="v9.9",
    )

    created = client.post("/api/v1/jobs", json=payload)
    job_id = created.json()["job_id"]
    body = _await_terminal(client, job_id)

    assert body["gate_decision"] == "FALLBACK"


def test_events_are_immutable_and_ordered(client: Any) -> None:
    created = client.post("/api/v1/jobs", json=_job_payload())
    job_id = created.json()["job_id"]

    events = _await_terminal(client, job_id)["events"]

    ids = [event["event_id"] for event in events]
    assert ids == sorted(ids), "events must be returned in insertion order"
    assert len(set(ids)) == len(ids), "event ids must be unique"


def test_restart_resumes_unfinished_jobs(schema: str) -> None:
    """A job left unfinished must be picked up on the next application start."""
    import psycopg.sql as pgsql
    from fastapi.testclient import TestClient

    from services.rd_gate.api.app import build_app

    job_id = uuid.uuid4()
    conn = asyncio.run(_connect(DATABASE_URL))
    asyncio.run(_insert_unfinished(conn, schema, job_id))
    asyncio.run(_close(conn))

    app = build_app(
        database_url=DATABASE_URL,
        search_path=schema,
        api_key="",
        cors_origins=[],
    )
    with TestClient(app) as test_client:
        body = test_client.get(f"/api/v1/jobs/{job_id}").json()

    assert body["current_state"] == "COMPLETED", (
        "startup recovery must finish jobs left in a non-terminal state"
    )
    assert body["gate_decision"] in {"PASS", "NEEDS_REVIEW", "FALLBACK"}
    _ = pgsql


async def _connect(database_url: str) -> Any:
    import psycopg

    return await psycopg.AsyncConnection.connect(database_url, autocommit=True)


async def _close(conn: Any) -> None:
    await conn.close()


async def _insert_unfinished(conn: Any, schema: str, job_id: uuid.UUID) -> None:
    import psycopg.sql as pgsql

    await conn.execute(
        pgsql.SQL("SET search_path TO {}, public").format(pgsql.Identifier(schema))
    )
    await conn.execute(
        """
        INSERT INTO diagnose_jobs (
            job_id, idempotency_key, job_type, target_component, rev_version,
            input_payload, current_state
        ) VALUES (%s, %s, 'esp32_panic', 'ESP32', 'v3.1', %s, 'PARSE_INPUT')
        """,
        (
            job_id,
            f"resume-{job_id.hex[:8]}",
            json.dumps(
                {
                    "raw_log": (
                        "Guru Meditation Error: Core 0 panic'ed (StoreProhibited). "
                        "Exception was unhandled.\n"
                        "Core 0 register dump:\n"
                        "PC      : 0x400e14ed  EXCCAUSE: 0x0000001d\n"
                        "EXCVADDR: 0x00000000\n\n"
                        "Backtrace: 0x400e14ed:0x3ffb5030\n"
                    ),
                    "chip_rev": "v3.0",
                    "idf_version": "v4.4.6",
                    "release_action": False,
                }
            ),
        ),
    )


async def _iter_events(client: Any, job_id: str) -> AsyncIterator[str]:
    with client.stream("GET", f"/api/v1/jobs/{job_id}/events") as response:
        for line in response.iter_lines():
            yield line


def test_unknown_errata_code_falls_back_via_api(client: Any) -> None:
    """A fabricated errata code must be blocked by the online gate, not just evals."""
    payload = _job_payload(
        idempotency_key="key-unknown-code",
        input_payload={
            "raw_log": (
                "Guru Meditation Error: Core 0 panic'ed (CPU-9.99). "
                "Exception was unhandled.\n"
                "Core 0 register dump:\n"
                "PC      : 0x400e14ed  EXCCAUSE: 0x0000001d\n"
                "EXCVADDR: 0x00000000\n\n"
                "Backtrace: 0x400e14ed:0x3ffb5030\n"
            ),
            "chip_rev": "v3.0",
            "idf_version": "v4.4.6",
            "release_action": False,
        },
    )

    created = client.post("/api/v1/jobs", json=payload)
    job_id = created.json()["job_id"]
    body = _await_terminal(client, job_id)

    assert body["gate_decision"] == "FALLBACK"


def test_same_key_different_job_type_conflicts(client: Any) -> None:
    client.post("/api/v1/jobs", json=_job_payload())
    changed = _job_payload(
        job_type="smps_dvt_release",
        target_component="LM5146",
        rev_version="Rev A",
        input_payload={"measurements": {}, "spec_rev": "x"},
    )

    response = client.post("/api/v1/jobs", json=changed)

    assert response.status_code == 409


def test_same_key_different_target_component_conflicts(client: Any) -> None:
    client.post("/api/v1/jobs", json=_job_payload())
    changed = _job_payload(target_component="LM5146")

    response = client.post("/api/v1/jobs", json=changed)

    assert response.status_code == 409


def test_same_key_different_rev_version_conflicts(client: Any) -> None:
    client.post("/api/v1/jobs", json=_job_payload())
    changed = _job_payload(rev_version="v9.9")

    response = client.post("/api/v1/jobs", json=changed)

    assert response.status_code == 409


def test_review_golden_case_stores_real_input_payload(client: Any, schema: str) -> None:
    created = client.post("/api/v1/jobs", json=_job_payload())
    job_id = created.json()["job_id"]
    _await_terminal(client, job_id)
    submitted = _job_payload()["input_payload"]

    client.post(
        f"/api/v1/jobs/{job_id}/review",
        json={
            "reviewer": "carol",
            "decision": "APPROVED",
            "correction_notes": "ok",
            "promote_to_golden": True,
            "scenario_type": "errata_hit",
        },
    )

    import psycopg
    import psycopg.sql as pgsql

    async def fetch() -> dict[str, Any]:
        conn = await psycopg.AsyncConnection.connect(DATABASE_URL, autocommit=True)
        try:
            await conn.execute(
                pgsql.SQL("SET search_path TO {}, public").format(
                    pgsql.Identifier(schema)
                )
            )
            row = await (
                await conn.execute(
                    "SELECT input_payload FROM golden_cases WHERE source_job_id = %s",
                    (job_id,),
                )
            ).fetchone()
            return row[0] if row else {}
        finally:
            await conn.close()

    stored = asyncio.run(fetch())
    assert stored == submitted, "golden case must store the job's real input"


def test_create_job_returns_before_execution_finishes(client: Any) -> None:
    """POST must not block on execution; the job finishes in the background."""
    response = client.post("/api/v1/jobs", json=_job_payload())

    assert response.status_code in (200, 201)
    body = response.json()
    assert body["job_id"]
    # It may already be COMPLETED if the worker won the race, but it must never
    # be FAILED just because the request returned early.
    assert body["current_state"] in {"INIT", "PARSE_INPUT", "COMPLETED"}

    final = _await_terminal(client, body["job_id"])
    assert final["current_state"] == "COMPLETED"
