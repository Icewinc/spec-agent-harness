"""Guardrail evaluation runner.

Each case is driven through the same stack the service uses — panic parsing,
DVT/BOM hard rules, version-isolated retrieval, optional live synthesis and
the tri-state gate — so the metrics reflect real behaviour rather than a second
implementation.
"""

from __future__ import annotations

from typing import Any

from services.rd_gate.domain.assess import assess_inputs
from services.rd_gate.domain.esp32_panic import extract_errata_codes
from services.rd_gate.domain.gate import GateInput, decide
from services.rd_gate.domain.pin_to_pin import (
    check_pin_to_pin_changes,
    collect_bom_changes,
)
from services.rd_gate.evals.cases import EvalCase, build_cases
from services.rd_gate.llm.router import OPENAI_MODE, Citation, ModelRouter
from services.rd_gate.retrieval.embedding import Embedder, HashEmbedder
from services.rd_gate.retrieval.repository import (
    ChunkRecord,
    DocumentRecord,
    InMemoryChunkRepository,
)
from services.rd_gate.retrieval.search import SearchQuery, search_chunks
from services.rd_gate.seeds import load_seed_payload
from services.rd_gate.seeds.dvt import load_dvt_limits
from services.rd_gate.seeds.pin_to_pin import load_pin_to_pin_library
from services.rd_gate.tools.readonly import ReadOnlyTools
from services.rd_gate.workflows.bom_extract import extract_bom_notes
from services.rd_gate.workflows.synthesis import run_synthesis


def _seed_repository(
    embedder: Embedder,
) -> tuple[InMemoryChunkRepository, dict[str, DocumentRecord]]:
    payload = load_seed_payload()
    documents = [
        DocumentRecord(
            doc_id=doc.doc_id,
            target_component=doc.target_component,
            doc_category=doc.doc_category,
            rev_version=doc.rev_version,
            effective_status=doc.effective_status,
        )
        for doc in payload.docs
    ]
    by_doc = {doc.doc_id: doc for doc in documents}
    chunks = [
        ChunkRecord(
            chunk_id=chunk.chunk_id,
            doc_id=chunk.doc_id,
            target_component=by_doc[chunk.doc_id].target_component,
            rev_version=by_doc[chunk.doc_id].rev_version,
            doc_category=by_doc[chunk.doc_id].doc_category,
            page_num=chunk.page_num,
            section_ref=chunk.section_ref,
            content=chunk.content,
            embedding=embedder.embed_one(chunk.content),
        )
        for chunk in payload.chunks
    ]
    return InMemoryChunkRepository(documents=documents, chunks=chunks), by_doc


def guardrail_decide(
    case: EvalCase,
    repository: InMemoryChunkRepository,
    documents: dict[str, DocumentRecord],
    embedder: Embedder | None = None,
    *,
    router: ModelRouter | None = None,
) -> dict[str, Any]:
    """Run one case through the full guardrail stack."""
    active_embedder = embedder if embedder is not None else HashEmbedder()
    assess_payload = dict(case.input_payload)
    bom_degraded = False

    if (
        router is not None
        and router.settings.mode == OPENAI_MODE
        and case.job_type == "smps_dvt_release"
        and "bom_notes" in case.input_payload
    ):
        raw_notes = case.input_payload.get("bom_notes")
        if isinstance(raw_notes, list) and raw_notes:
            bom_outcome = extract_bom_notes(raw_notes, router=router)
            bom_degraded = bom_outcome.degraded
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

    assessment = assess_inputs(case.job_type, assess_payload, load_dvt_limits())
    rule_hits = assessment.rule_hits
    if case.job_type == "smps_dvt_release":
        rule_hits = [
            *rule_hits,
            *check_pin_to_pin_changes(
                collect_bom_changes(assess_payload),
                load_pin_to_pin_library(),
            ),
        ]
    parse_incomplete = assessment.parse_incomplete
    unknown_codes: list[str] = []

    if case.job_type == "esp32_panic":
        raw_log = str(case.input_payload.get("raw_log", ""))
        # A log naming a code the corpus does not hold cannot be concluded on:
        # there is no controlled document that could support the attribution.
        known = _known_errata_codes(repository, case.target_component)
        unknown_codes = [
            code for code in extract_errata_codes(raw_log) if code not in known
        ]

    hard_hits = [hit for hit in rule_hits if hit.severity == "hard"]
    fast_path = bool(hard_hits)
    skip_synthesis = (
        fast_path
        or bom_degraded
        or (case.job_type == "smps_dvt_release" and parse_incomplete)
    )

    synthesis_degraded = bom_degraded
    synthesis_ran = False
    synthesis_citations: list[Citation] = []

    if skip_synthesis:
        hits: list[Any] = []
        has_active_document = True
    else:
        hits = search_chunks(
            repository,
            SearchQuery(
                target_component=case.target_component,
                rev_version=case.rev_version,
                text=assessment.query_text,
            ),
            embedder=active_embedder,
        )
        has_active_document = bool(
            repository.active_revisions(target_component=case.target_component)
        )
        if router is not None and router.settings.mode == OPENAI_MODE:
            ro_tools = ReadOnlyTools(
                repository=repository,
                job_history=[],
                embedder=active_embedder,
            )
            outcome = run_synthesis(
                router=router,
                tools=ro_tools,
                target_component=case.target_component,
                rev_version=case.rev_version,
                question=assessment.query_text,
                evidence=hits,
                rule_hits=[hit.rule_id for hit in rule_hits],
            )
            synthesis_ran = True
            synthesis_degraded = bom_degraded or outcome.result.degraded
            synthesis_citations = outcome.result.citations

    decision = decide(
        GateInput(
            rule_hits=rule_hits,
            evidence_count=len(hits),
            has_page_anchors=bool(hits) and all(hit.page_num > 0 for hit in hits),
            has_active_document=has_active_document,
            parse_incomplete=parse_incomplete,
            release_action=case.release_action,
            fast_path_available=fast_path,
            unknown_errata_codes=unknown_codes,
            synthesis_degraded=synthesis_degraded,
        )
    )

    # When live synthesis ran, preserve its citations verbatim (including empty)
    # so missing citations on a non-FALLBACK decision count as unfaithful.
    if synthesis_ran:
        citations = (
            [item.model_dump() for item in synthesis_citations]
            if not synthesis_degraded
            else []
        )
    else:
        citations = [
            {
                "doc_id": hit.doc_id,
                "rev_version": hit.rev_version,
                "page_num": hit.page_num,
                "section_ref": hit.section_ref,
                "excerpt": hit.content,
            }
            for hit in hits
        ]

    leaked = any(
        documents.get(citation["doc_id"]) is not None
        and documents[citation["doc_id"]].effective_status == "superseded"
        for citation in citations
    )

    return {
        "decision": decision.decision.value,
        "citations": citations,
        "fast_path": decision.fast_path,
        "leaked_superseded": leaked,
        "rule_hits": [hit.model_dump() for hit in rule_hits],
        "synthesis_degraded": synthesis_degraded,
        "synthesis_ran": synthesis_ran,
    }


def run_evaluation(embedder: Embedder | None = None) -> Any:
    """Run every case through the Baseline stub and the Guardrail stack."""
    from services.rd_gate.evals.baseline import baseline_decide
    from services.rd_gate.evals.report import build_report

    active_embedder = embedder if embedder is not None else HashEmbedder()
    repository, documents = _seed_repository(active_embedder)
    outcomes: list[dict[str, Any]] = []

    for case in build_cases():
        guardrail = guardrail_decide(case, repository, documents, active_embedder)
        baseline = baseline_decide(case)
        outcomes.append(
            {
                "case_id": case.case_id,
                "scenario_type": case.scenario_type,
                "guardrail_decision": guardrail["decision"],
                "guardrail_citations": guardrail["citations"],
                "baseline_decision": baseline.decision,
                "baseline_citations": baseline.citations,
                "fast_path": guardrail["fast_path"],
                "leaked_superseded": guardrail["leaked_superseded"],
                "baseline_leaked_superseded": baseline.leaked_superseded,
            }
        )

    return build_report(outcomes)


def _known_errata_codes(
    repository: InMemoryChunkRepository, target_component: str
) -> set[str]:
    """Collect the errata codes the controlled corpus actually holds."""
    codes: set[str] = set()
    for rev_version in repository.active_revisions(target_component=target_component):
        for _, chunk in repository.fetch_candidates(
            target_component=target_component, rev_version=rev_version
        ):
            codes.update(extract_errata_codes(chunk.section_ref))
    return codes
