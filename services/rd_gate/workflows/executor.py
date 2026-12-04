"""Background job executor.

A single worker drives each job through the explicit state machine, persisting
one immutable event per step. Execution is decoupled from SSE consumption: a
disconnected client never interrupts a running job, and a restart resumes
unfinished work by claiming rows with ``FOR UPDATE SKIP LOCKED``.
"""

from __future__ import annotations

import json
from importlib.resources import files
from typing import Any

from psycopg import AsyncConnection

from services.rd_gate.api.repository import JobRepository
from services.rd_gate.domain.bom_rules import BomChangeItem, evaluate_bom_changes
from services.rd_gate.domain.dvt_rules import DvtLimits, RuleHit, evaluate_dvt
from services.rd_gate.domain.esp32_panic import parse_panic
from services.rd_gate.domain.gate import GateInput, decide
from services.rd_gate.llm.router import ModelRouter, load_settings
from services.rd_gate.retrieval.embedding import hash_embedding
from services.rd_gate.retrieval.search import SearchQuery, search_chunks
from services.rd_gate.workflows.state_machine import JobState, transition

MIN_EVIDENCE = 2


class _DatabaseChunkRepository:
    """Chunk repository backed by PostgreSQL, joining the parent document.

    The parent ``controlled_docs`` row is the only authority for version
    filtering, so a tampered child row cannot leak a superseded chunk.
    """

    def __init__(self, conn: AsyncConnection[Any]) -> None:
        self._conn = conn

    async def fetch_candidates(
        self, *, target_component: str, rev_version: str
    ) -> list[tuple[Any, Any]]:
        from services.rd_gate.retrieval.repository import ChunkRecord, DocumentRecord

        rows = await (
            await self._conn.execute(
                """
                SELECT d.doc_id, d.target_component, d.doc_category, d.rev_version,
                       d.effective_status,
                       c.chunk_id, c.doc_id, c.target_component, c.rev_version,
                       c.doc_category, c.page_num, c.section_ref, c.content,
                       c.embedding::text
                FROM doc_chunks AS c
                INNER JOIN controlled_docs AS d ON d.doc_id = c.doc_id
                WHERE d.effective_status = 'active'
                  AND d.target_component = %s
                  AND d.rev_version = %s
                """,
                (target_component, rev_version),
            )
        ).fetchall()

        candidates: list[tuple[Any, Any]] = []
        for row in rows:
            document = DocumentRecord(
                doc_id=str(row[0]),
                target_component=str(row[1]),
                doc_category=str(row[2]),
                rev_version=str(row[3]),
                effective_status=str(row[4]),
            )
            chunk = ChunkRecord(
                chunk_id=str(row[5]),
                doc_id=str(row[6]),
                target_component=str(row[7]),
                rev_version=str(row[8]),
                doc_category=str(row[9]),
                page_num=int(row[10]),
                section_ref=str(row[11]),
                content=str(row[12]),
                embedding=hash_embedding(str(row[12])),
            )
            candidates.append((document, chunk))
        return candidates

    async def active_revisions(self, *, target_component: str) -> list[str]:
        rows = await (
            await self._conn.execute(
                "SELECT DISTINCT rev_version FROM controlled_docs "
                "WHERE effective_status = 'active' AND target_component = %s",
                (target_component,),
            )
        ).fetchall()
        return sorted(str(row[0]) for row in rows)


def _load_dvt_limits() -> DvtLimits:
    """Load the versioned threshold seed.

    This lives in the executor, not in ``domain/``, so the domain layer stays
    zero-IO and receives plain data.
    """
    raw = (
        files("services.rd_gate.seeds")
        .joinpath("dvt_limits.json")
        .read_text(encoding="utf-8")
    )
    return DvtLimits.model_validate(json.loads(raw))


class JobExecutor:
    """Runs diagnosis jobs through the state machine with persisted events."""

    def __init__(self, repository: JobRepository) -> None:
        self._repository = repository

    async def run_job(
        self,
        conn: AsyncConnection[Any],
        *,
        job_id: str,
        job_type: str,
        target_component: str,
        rev_version: str,
        input_payload: dict[str, Any],
    ) -> None:
        """Drive one job to a terminal state, persisting each step."""
        try:
            await self._execute(
                conn,
                job_id=job_id,
                job_type=job_type,
                target_component=target_component,
                rev_version=rev_version,
                input_payload=input_payload,
            )
        except Exception as exc:  # noqa: BLE001 - the failure must be persisted
            await self._repository.fail_job(conn, job_id=job_id, reason=str(exc))

    async def _execute(
        self,
        conn: AsyncConnection[Any],
        *,
        job_id: str,
        job_type: str,
        target_component: str,
        rev_version: str,
        input_payload: dict[str, Any],
    ) -> None:
        state = JobState.INIT
        state = transition(state, JobState.PARSE_INPUT)
        await self._repository.update_state(conn, job_id=job_id, state=state)
        await self._repository.append_event(
            conn,
            job_id=job_id,
            step_name="PARSE_INPUT",
            event_type="state_changed",
            payload={"state": state.value},
        )

        rule_hits: list[RuleHit] = []
        parse_incomplete = False
        query_text = target_component

        if job_type == "esp32_panic":
            report = parse_panic(str(input_payload.get("raw_log", "")))
            parse_incomplete = report.parse_incomplete
            await self._repository.append_event(
                conn,
                job_id=job_id,
                step_name="PARSE_INPUT",
                event_type="tool_called",
                payload={
                    "panic_kind": report.panic_kind,
                    "core_id": report.core_id,
                    "exccause": report.exccause,
                    "parse_incomplete": report.parse_incomplete,
                },
            )
            if report.guru_reason:
                query_text = report.guru_reason
            if report.exccause is not None:
                query_text = f"{query_text} EXCCAUSE {report.exccause:#x}"
        else:
            measurements = input_payload.get("measurements", {})
            hits = evaluate_dvt(
                measurements if isinstance(measurements, dict) else {},
                _load_dvt_limits(),
            )
            rule_hits.extend(hits)
            bom_diff = input_payload.get("bom_diff", [])
            if isinstance(bom_diff, list):
                rule_hits.extend(
                    evaluate_bom_changes(
                        [BomChangeItem.model_validate(item) for item in bom_diff]
                    )
                )
            query_text = "dead-time ripple input voltage"

        state = transition(state, JobState.FAST_RULE_CHECK)
        await self._repository.update_state(conn, job_id=job_id, state=state)
        for hit in rule_hits:
            await self._repository.append_event(
                conn,
                job_id=job_id,
                step_name="FAST_RULE_CHECK",
                event_type="rule_hit",
                payload=hit.model_dump(),
            )

        hard_hits = [hit for hit in rule_hits if hit.severity == "hard"]
        fast_path = bool(hard_hits)

        if fast_path:
            # A known hard red line is a deterministic verdict, so retrieval and
            # synthesis are skipped and the job jumps straight to GATE_DECIDE.
            state = transition(state, JobState.GATE_DECIDE)
            await self._repository.update_state(conn, job_id=job_id, state=state)
            await self._repository.append_event(
                conn,
                job_id=job_id,
                step_name="GATE_DECIDE",
                event_type="state_changed",
                payload={"state": state.value, "fast_path": True},
            )
            evidence: list[Any] = []
            has_active_document = True
        else:
            state = transition(state, JobState.DOC_RETRIEVE)
            await self._repository.update_state(conn, job_id=job_id, state=state)
            repository = _DatabaseChunkRepository(conn)
            evidence = await self._search(
                repository, target_component, rev_version, query_text
            )
            has_active_document = bool(
                await repository.active_revisions(target_component=target_component)
            )
            await self._repository.append_event(
                conn,
                job_id=job_id,
                step_name="DOC_RETRIEVE",
                event_type="tool_called",
                payload={"evidence_count": len(evidence)},
            )

            state = transition(state, JobState.SYNTHESIZE)
            await self._repository.update_state(conn, job_id=job_id, state=state)
            router = ModelRouter(load_settings())
            synthesis = router.synthesize(
                question=query_text,
                evidence=[item.content for item in evidence],
                rule_hits=[hit.rule_id for hit in rule_hits],
            )
            await self._repository.append_event(
                conn,
                job_id=job_id,
                step_name="SYNTHESIZE",
                event_type="tool_called",
                payload={"mode": synthesis.mode, "degraded": synthesis.degraded},
            )

        if not fast_path:
            state = transition(state, JobState.GATE_DECIDE)
            await self._repository.update_state(conn, job_id=job_id, state=state)

        decision = decide(
            GateInput(
                rule_hits=rule_hits,
                evidence_count=len(evidence),
                has_page_anchors=bool(evidence)
                and all(item.page_num > 0 for item in evidence),
                has_active_document=has_active_document,
                parse_incomplete=parse_incomplete,
                release_action=bool(input_payload.get("release_action", False)),
                fast_path_available=fast_path,
            )
        )
        await self._repository.append_event(
            conn,
            job_id=job_id,
            step_name="GATE_DECIDE",
            event_type="gate_decided",
            payload={
                "decision": decision.decision.value,
                "reasons": decision.reasons,
                "fast_path": decision.fast_path,
            },
        )

        result_payload = {
            "decision": decision.decision.value,
            "findings": [hit.message for hit in rule_hits],
            "citations": [
                {
                    "doc_id": item.doc_id,
                    "rev_version": item.rev_version,
                    "page_num": item.page_num,
                    "section_ref": item.section_ref,
                    "excerpt": item.content,
                }
                for item in evidence
            ],
            "rule_hits": [hit.model_dump() for hit in rule_hits],
            "mode": "offline_deterministic",
            "fast_path": decision.fast_path,
        }
        await self._repository.complete_job(
            conn,
            job_id=job_id,
            gate_decision=decision.decision.value,
            result_payload=result_payload,
        )
        await self._repository.append_event(
            conn,
            job_id=job_id,
            step_name="COMPLETED",
            event_type="state_changed",
            payload={"state": JobState.COMPLETED.value},
        )

    async def _search(
        self,
        repository: _DatabaseChunkRepository,
        target_component: str,
        rev_version: str,
        query_text: str,
    ) -> list[Any]:
        candidates = await repository.fetch_candidates(
            target_component=target_component, rev_version=rev_version
        )
        if not candidates:
            return []

        class _Snapshot:
            def __init__(self, items: list[tuple[Any, Any]]) -> None:
                self._items = items

            def fetch_candidates(
                self, *, target_component: str, rev_version: str
            ) -> list[tuple[Any, Any]]:
                return [
                    (document, chunk)
                    for document, chunk in self._items
                    if document.target_component == target_component
                    and document.rev_version == rev_version
                ]

            def active_revisions(self, *, target_component: str) -> list[str]:
                return sorted(
                    {
                        document.rev_version
                        for document, _ in self._items
                        if document.target_component == target_component
                    }
                )

        return search_chunks(
            _Snapshot(candidates),
            SearchQuery(
                target_component=target_component,
                rev_version=rev_version,
                text=query_text,
            ),
        )

    async def resume_unfinished(
        self, conn: AsyncConnection[Any], *, limit: int = 10
    ) -> int:
        """Claim and finish jobs left non-terminal by a previous process."""
        claimed = await self._repository.claim_unfinished(conn, limit=limit)
        for job_id, job_type, target_component, rev_version, input_payload in claimed:
            await self.run_job(
                conn,
                job_id=job_id,
                job_type=job_type,
                target_component=target_component,
                rev_version=rev_version,
                input_payload=input_payload,
            )
        return len(claimed)
