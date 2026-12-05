"""Background job executor.

A single worker drives each job through the explicit state machine, persisting
one immutable event per step. Execution is decoupled from SSE consumption: a
disconnected client never interrupts a running job, and a restart resumes
unfinished work by claiming rows with ``FOR UPDATE SKIP LOCKED``.

The assessment of a payload (rule hits, parse verdict) is delegated to
:func:`services.rd_gate.domain.assess.assess_inputs`, the same function the
offline evaluation uses, so the two paths cannot diverge.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from psycopg import AsyncConnection

from services.rd_gate.domain.assess import assess_inputs
from services.rd_gate.domain.esp32_panic import extract_errata_codes
from services.rd_gate.domain.gate import GateInput, decide
from services.rd_gate.domain.pin_to_pin import (
    check_pin_to_pin_changes,
    collect_bom_changes,
)
from services.rd_gate.llm.router import (
    LIVE_MODE,
    OFFLINE_MODE,
    OPENAI_MODE,
    Citation,
    ModelRouter,
    load_settings,
)
from services.rd_gate.retrieval.embedding import Embedder, get_embedder
from services.rd_gate.retrieval.repository import ChunkRecord, DocumentRecord
from services.rd_gate.retrieval.search import RankedChunk, SearchQuery, search_chunks
from services.rd_gate.seeds.dvt import load_dvt_limits
from services.rd_gate.seeds.pin_to_pin import load_pin_to_pin_library
from services.rd_gate.tools.readonly import ReadOnlyTools
from services.rd_gate.workflows.bom_extract import extract_bom_notes
from services.rd_gate.workflows.state_machine import JobState, transition
from services.rd_gate.workflows.synthesis import run_synthesis

if TYPE_CHECKING:
    from services.rd_gate.api.repository import JobRepository


def _parse_vector_text(text: str) -> list[float]:
    """Parse pgvector's text representation of a stored vector.

    The stored vector is authoritative: it is what the database actually ranks
    on, so the executor must not recompute it from the content and risk drifting
    from persisted data.
    """
    body = text.strip().strip("[]")
    if not body:
        return []
    return [float(part) for part in body.split(",")]


class _DatabaseChunkRepository:
    """Read access to active chunks, always joining the parent document row.

    The parent ``controlled_docs`` row is the only authority for version
    filtering, so a tampered child row cannot leak a superseded chunk. The
    embedding is taken from the stored column rather than recomputed.
    """

    def __init__(self, conn: AsyncConnection[Any], *, embedder_id: str) -> None:
        self._conn = conn
        self._embedder_id = embedder_id

    async def fetch_candidates(
        self, *, target_component: str, rev_version: str
    ) -> list[tuple[DocumentRecord, ChunkRecord]]:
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
                  AND c.embedder_id = %s
                """,
                (target_component, rev_version, self._embedder_id),
            )
        ).fetchall()

        candidates: list[tuple[DocumentRecord, ChunkRecord]] = []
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
                embedding=_parse_vector_text(str(row[13])),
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

    async def known_errata_codes(self, *, target_component: str) -> set[str]:
        """Collect the errata codes the active controlled corpus holds."""
        rows = await (
            await self._conn.execute(
                """
                SELECT c.section_ref
                FROM doc_chunks AS c
                INNER JOIN controlled_docs AS d ON d.doc_id = c.doc_id
                WHERE d.effective_status = 'active' AND d.target_component = %s
                """,
                (target_component,),
            )
        ).fetchall()
        codes: set[str] = set()
        for row in rows:
            codes.update(extract_errata_codes(str(row[0])))
        return codes


class _CandidateSnapshot:
    """A synchronous view over candidates already fetched from the database.

    The shared :func:`search_chunks` is synchronous, so the executor fetches the
    version-scoped candidates once and wraps them here rather than threading an
    async repository through the ranking code.
    """

    def __init__(self, items: list[tuple[DocumentRecord, ChunkRecord]]) -> None:
        self._items = items

    def fetch_candidates(
        self, *, target_component: str, rev_version: str
    ) -> list[tuple[DocumentRecord, ChunkRecord]]:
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


class JobExecutor:
    """Runs diagnosis jobs through the state machine with persisted events."""

    def __init__(
        self,
        repository: JobRepository,
        *,
        embedder: Embedder | None = None,
        router: ModelRouter | None = None,
    ) -> None:
        self._repository = repository
        self._embedder = embedder if embedder is not None else get_embedder()
        self._router = router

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
        state = transition(JobState.INIT, JobState.PARSE_INPUT)
        await self._repository.update_state(conn, job_id=job_id, state=state)
        await self._repository.append_event(
            conn,
            job_id=job_id,
            step_name="PARSE_INPUT",
            event_type="state_changed",
            payload={"state": state.value},
        )

        router = (
            self._router if self._router is not None else ModelRouter(load_settings())
        )
        assess_payload = dict(input_payload)
        bom_degraded = False
        bom_llm_invoked = False

        if job_type == "smps_dvt_release" and "bom_notes" in input_payload:
            raw_notes = input_payload.get("bom_notes")
            if isinstance(raw_notes, list) and raw_notes:
                bom_outcome = await asyncio.to_thread(
                    extract_bom_notes, raw_notes, router=router
                )
                bom_degraded = bom_outcome.degraded
                bom_llm_invoked = any(
                    ev.extractor == "llm" for ev in bom_outcome.events
                )
                for ev in bom_outcome.events:
                    await self._repository.append_event(
                        conn,
                        job_id=job_id,
                        step_name="PARSE_INPUT",
                        event_type="tool_called",
                        payload=ev.model_dump(),
                    )
                existing_diff = assess_payload.get("bom_diff")
                merged_diff: list[Any] = (
                    list(existing_diff) if isinstance(existing_diff, list) else []
                )
                merged_diff.extend(item.model_dump() for item in bom_outcome.changes)
                assess_payload["bom_diff"] = merged_diff
                assess_payload["bom_notes"] = [
                    raw_notes[idx] for idx in bom_outcome.unresolved_indices
                ]
            elif raw_notes is not None and not isinstance(raw_notes, list):
                bom_degraded = True

        assessment = assess_inputs(job_type, assess_payload, load_dvt_limits())
        rule_hits = assessment.rule_hits
        if job_type == "smps_dvt_release":
            rule_hits = [
                *rule_hits,
                *check_pin_to_pin_changes(
                    collect_bom_changes(assess_payload),
                    load_pin_to_pin_library(),
                ),
            ]
        parse_incomplete = assessment.parse_incomplete

        unknown_codes: list[str] = []
        query_text = assessment.query_text

        if job_type == "esp32_panic":
            report = assessment.panic_report
            assert report is not None
            raw_log = str(input_payload.get("raw_log", ""))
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

            repository = _DatabaseChunkRepository(
                conn, embedder_id=self._embedder.embed_id
            )
            known = await repository.known_errata_codes(
                target_component=target_component
            )
            unknown_codes = [
                code for code in extract_errata_codes(raw_log) if code not in known
            ]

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
        skip_llm_flow = (
            fast_path
            or bom_degraded
            or (job_type == "smps_dvt_release" and parse_incomplete)
        )

        evidence: list[RankedChunk] = []
        has_active_document = True
        synthesis_mode = (
            LIVE_MODE
            if (router.settings.mode == OPENAI_MODE and bom_llm_invoked)
            else OFFLINE_MODE
        )
        synthesis_degraded = bom_degraded
        synthesis_findings: list[str] = []
        synthesis_citations: list[Citation] = []

        if skip_llm_flow:
            # A deterministic hard red line or failed BOM extraction can jump
            # straight to GATE_DECIDE without invoking retrieval or synthesis.
            state = transition(state, JobState.GATE_DECIDE)
            await self._repository.update_state(conn, job_id=job_id, state=state)
            await self._repository.append_event(
                conn,
                job_id=job_id,
                step_name="GATE_DECIDE",
                event_type="state_changed",
                payload={"state": state.value, "fast_path": fast_path},
            )
        else:
            state = transition(state, JobState.DOC_RETRIEVE)
            await self._repository.update_state(conn, job_id=job_id, state=state)
            repository = _DatabaseChunkRepository(
                conn, embedder_id=self._embedder.embed_id
            )
            candidates = await repository.fetch_candidates(
                target_component=target_component, rev_version=rev_version
            )
            snapshot = _CandidateSnapshot(candidates)
            evidence = (
                search_chunks(
                    snapshot,
                    SearchQuery(
                        target_component=target_component,
                        rev_version=rev_version,
                        text=query_text,
                    ),
                    embedder=self._embedder,
                )
                if candidates
                else []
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
            ro_tools = ReadOnlyTools(
                repository=snapshot,
                job_history=[],
                embedder=self._embedder,
            )
            outcome = await asyncio.to_thread(
                run_synthesis,
                router=router,
                tools=ro_tools,
                target_component=target_component,
                rev_version=rev_version,
                question=query_text,
                evidence=evidence,
                rule_hits=[hit.rule_id for hit in rule_hits],
            )
            for tool_event in outcome.tool_events:
                await self._repository.append_event(
                    conn,
                    job_id=job_id,
                    step_name="SYNTHESIZE",
                    event_type="tool_called",
                    payload=tool_event,
                )
            synthesis = outcome.result
            synthesis_mode = synthesis.mode
            synthesis_degraded = bom_degraded or synthesis.degraded
            synthesis_findings = synthesis.findings
            synthesis_citations = synthesis.citations
            await self._repository.append_event(
                conn,
                job_id=job_id,
                step_name="SYNTHESIZE",
                event_type="tool_called",
                payload={"mode": synthesis.mode, "degraded": synthesis.degraded},
            )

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
                unknown_errata_codes=unknown_codes,
                synthesis_degraded=synthesis_degraded,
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

        findings = [hit.message for hit in rule_hits]
        findings.extend(synthesis_findings)
        # Production keeps retrieval evidence when synthesis returns no validated
        # citations, so the result is still auditable. The evaluation computes
        # provenance over model citations only; this explicit source label keeps
        # the two semantics from being confused.
        if synthesis_citations and not synthesis_degraded:
            citations_payload = [item.model_dump() for item in synthesis_citations]
            citations_source = "synthesis"
        elif evidence:
            citations_payload = [
                {
                    "doc_id": item.doc_id,
                    "rev_version": item.rev_version,
                    "page_num": item.page_num,
                    "section_ref": item.section_ref,
                    "excerpt": item.content,
                }
                for item in evidence
            ]
            citations_source = "retrieval_fallback"
        else:
            citations_payload = []
            citations_source = "none"
        result_payload = {
            "decision": decision.decision.value,
            "findings": findings,
            "citations": citations_payload,
            "citations_source": citations_source,
            "rule_hits": [hit.model_dump() for hit in rule_hits],
            "mode": synthesis_mode,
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
