"""FastAPI service for the RD gate platform.

Five endpoints: health, job creation with idempotency, job detail, an SSE event
stream with resume support, and human review. Write endpoints require an
``X-API-Key`` when ``RD_GATE_API_KEY`` is set; reads stay open so a local
console can poll without credentials.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from services.rd_gate.api.repository import JobRepository
from services.rd_gate.api.schemas import (
    CreateJobRequest,
    CreateJobResponse,
    HealthResponse,
    JobDetail,
    JobEventModel,
    ReviewRequest,
    ReviewResponse,
)
from services.rd_gate.workflows.executor import JobExecutor

HEARTBEAT_SECONDS = 15.0
POLL_SECONDS = 0.2
TERMINAL_JOB_STATES = {"COMPLETED", "FAILED"}


def _default_api_key() -> str:
    return os.environ.get("RD_GATE_API_KEY", "").strip()


def _default_cors_origins() -> list[str]:
    raw = os.environ.get("RD_GATE_CORS_ORIGINS", "").strip()
    return [item.strip() for item in raw.split(",") if item.strip()]


def _default_database_url() -> str:
    return os.environ.get("RD_GATE_DATABASE_URL", "").strip()


def build_app(
    *,
    database_url: str | None = None,
    search_path: str = "",
    api_key: str | None = None,
    cors_origins: list[str] | None = None,
) -> FastAPI:
    """Build the application with an explicit configuration.

    Taking configuration as arguments keeps the app testable against a
    throwaway schema without mutating process-wide environment state.
    """
    resolved_url = database_url if database_url is not None else _default_database_url()
    resolved_key = api_key if api_key is not None else _default_api_key()
    resolved_origins = (
        cors_origins if cors_origins is not None else _default_cors_origins()
    )

    repository = JobRepository(database_url=resolved_url, search_path=search_path)
    executor = JobExecutor(repository)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.repository = repository
        app.state.executor = executor
        # A restart must pick up jobs the previous process left unfinished.
        conn = await repository.connect()
        try:
            await executor.resume_unfinished(conn)
        finally:
            await conn.close()
        yield

    app = FastAPI(title="RD Gate Platform", version="1.0.0", lifespan=lifespan)

    if resolved_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=resolved_origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["*"],
        )

    def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
        if not resolved_key:
            return
        if x_api_key != resolved_key:
            raise HTTPException(status_code=401, detail="invalid or missing X-API-Key")

    @app.get("/healthz", response_model=HealthResponse)
    async def healthz(request: Request) -> HealthResponse:
        repo: JobRepository = request.app.state.repository
        conn = await repo.connect()
        try:
            await repo.ping(conn)
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        finally:
            await conn.close()
        return HealthResponse(status="ok", database="ok")

    @app.post(
        "/api/v1/jobs",
        response_model=CreateJobResponse,
        status_code=201,
        dependencies=[Depends(require_api_key)],
    )
    async def create_job(
        payload: CreateJobRequest, request: Request
    ) -> CreateJobResponse:
        repo: JobRepository = request.app.state.repository
        runner: JobExecutor = request.app.state.executor
        conn = await repo.connect()
        try:
            existing = await repo.find_by_idempotency_key(conn, payload.idempotency_key)
            if existing is not None:
                job_id, stored_payload = existing
                if stored_payload != payload.input_payload:
                    raise HTTPException(
                        status_code=409,
                        detail="idempotency_key already used with a different payload",
                    )
                detail = await repo.get_job(conn, job_id)
                assert detail is not None
                return CreateJobResponse(
                    job_id=job_id,
                    current_state=detail["current_state"],
                    gate_decision=detail["gate_decision"],
                )

            job_id = await repo.create_job(
                conn,
                idempotency_key=payload.idempotency_key,
                job_type=payload.job_type,
                target_component=payload.target_component,
                rev_version=payload.rev_version,
                input_payload=payload.input_payload,
            )
            await runner.run_job(
                conn,
                job_id=job_id,
                job_type=payload.job_type,
                target_component=payload.target_component,
                rev_version=payload.rev_version,
                input_payload=payload.input_payload,
            )
            detail = await repo.get_job(conn, job_id)
            assert detail is not None
        finally:
            await conn.close()

        return CreateJobResponse(
            job_id=job_id,
            current_state=detail["current_state"],
            gate_decision=detail["gate_decision"],
        )

    @app.get("/api/v1/jobs/{job_id}", response_model=JobDetail)
    async def get_job(job_id: str, request: Request) -> JobDetail:
        repo: JobRepository = request.app.state.repository
        conn = await repo.connect()
        try:
            detail = await repo.get_job(conn, job_id)
            if detail is None:
                raise HTTPException(status_code=404, detail="job not found")
            events = await repo.get_events(conn, job_id)
        finally:
            await conn.close()
        return JobDetail(
            job_id=detail["job_id"],
            job_type=detail["job_type"],
            target_component=detail["target_component"],
            rev_version=detail["rev_version"],
            current_state=detail["current_state"],
            gate_decision=detail["gate_decision"],
            final_human_decision=detail["final_human_decision"],
            result_payload=detail["result_payload"],
            events=[JobEventModel(**event) for event in events],
        )

    @app.get("/api/v1/jobs/{job_id}/events")
    async def stream_events(
        job_id: str,
        request: Request,
        last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
        after_event_id: int | None = Query(default=None),
    ) -> StreamingResponse:
        repo: JobRepository = request.app.state.repository
        resume_from = _resolve_resume_point(last_event_id, after_event_id)

        conn = await repo.connect()
        try:
            detail = await repo.get_job(conn, job_id)
        finally:
            await conn.close()
        if detail is None:
            raise HTTPException(status_code=404, detail="job not found")

        async def publish() -> AsyncIterator[str]:
            cursor = resume_from
            idle = 0.0
            while True:
                conn = await repo.connect()
                try:
                    events = await repo.get_events(conn, job_id, after_event_id=cursor)
                    current = await repo.get_job(conn, job_id)
                finally:
                    await conn.close()

                for event in events:
                    cursor = event["event_id"]
                    yield _format_sse(event)

                state = current["current_state"] if current else "FAILED"
                if state in TERMINAL_JOB_STATES and not events:
                    break
                if state in TERMINAL_JOB_STATES:
                    # Drain anything appended after the state flipped.
                    conn = await repo.connect()
                    try:
                        tail = await repo.get_events(
                            conn, job_id, after_event_id=cursor
                        )
                    finally:
                        await conn.close()
                    for event in tail:
                        cursor = event["event_id"]
                        yield _format_sse(event)
                    break

                idle += POLL_SECONDS
                if idle >= HEARTBEAT_SECONDS:
                    idle = 0.0
                    yield ": keep-alive\n\n"
                await asyncio.sleep(POLL_SECONDS)

        return StreamingResponse(publish(), media_type="text/event-stream")

    @app.post(
        "/api/v1/jobs/{job_id}/review",
        response_model=ReviewResponse,
        status_code=201,
        dependencies=[Depends(require_api_key)],
    )
    async def review_job(
        job_id: str, payload: ReviewRequest, request: Request
    ) -> ReviewResponse:
        repo: JobRepository = request.app.state.repository
        conn = await repo.connect()
        try:
            detail = await repo.get_job(conn, job_id)
            if detail is None:
                raise HTTPException(status_code=404, detail="job not found")

            result_payload = detail["result_payload"] or {}
            citations = result_payload.get("citations", [])
            review_id, golden_id = await repo.record_review(
                conn,
                job_id=job_id,
                reviewer=payload.reviewer,
                decision=payload.decision,
                correction_notes=payload.correction_notes,
                promote_to_golden=payload.promote_to_golden,
                scenario_type=payload.scenario_type,
                expected_decision=detail["gate_decision"],
                expected_citations=citations if isinstance(citations, list) else [],
                input_payload={},
            )
            await repo.append_event(
                conn,
                job_id=job_id,
                step_name="REVIEW",
                event_type="review_recorded",
                payload={
                    "reviewer": payload.reviewer,
                    "decision": payload.decision,
                    "promoted_to_golden": payload.promote_to_golden,
                },
            )
        finally:
            await conn.close()

        return ReviewResponse(
            review_id=review_id,
            job_id=job_id,
            final_human_decision=payload.decision,
            golden_case_id=golden_id,
        )

    return app


def _resolve_resume_point(last_event_id: str | None, after_event_id: int | None) -> int:
    """Return the event id to resume after, preferring the SSE header."""
    if last_event_id:
        try:
            return int(last_event_id)
        except ValueError:
            return 0
    if after_event_id is not None:
        return after_event_id
    return 0


def _format_sse(event: dict[str, Any]) -> str:
    return (
        f"id: {event['event_id']}\n"
        f"event: {event['event_type']}\n"
        f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
    )


app = build_app()
