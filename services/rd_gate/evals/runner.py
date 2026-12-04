"""Guardrail evaluation runner.

Each case is driven through the same stack the service uses — panic parsing,
DVT/BOM hard rules, version-isolated retrieval and the tri-state gate — so the
metrics reflect real behaviour rather than a second implementation.
"""

from __future__ import annotations

import json
from importlib.resources import files
from typing import Any

from services.rd_gate.domain.bom_rules import BomChangeItem, evaluate_bom_changes
from services.rd_gate.domain.dvt_rules import DvtLimits, RuleHit, evaluate_dvt
from services.rd_gate.domain.esp32_panic import extract_errata_codes, parse_panic
from services.rd_gate.domain.gate import GateInput, decide
from services.rd_gate.evals.cases import EvalCase, build_cases
from services.rd_gate.retrieval.embedding import hash_embedding
from services.rd_gate.retrieval.repository import (
    ChunkRecord,
    DocumentRecord,
    InMemoryChunkRepository,
)
from services.rd_gate.retrieval.search import SearchQuery, search_chunks
from services.rd_gate.seeds import load_seed_payload

MIN_EVIDENCE = 2


def _load_dvt_limits() -> DvtLimits:
    raw = (
        files("services.rd_gate.seeds")
        .joinpath("dvt_limits.json")
        .read_text(encoding="utf-8")
    )
    return DvtLimits.model_validate(json.loads(raw))


def _seed_repository() -> tuple[InMemoryChunkRepository, dict[str, DocumentRecord]]:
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
            embedding=hash_embedding(chunk.content),
        )
        for chunk in payload.chunks
    ]
    return InMemoryChunkRepository(documents=documents, chunks=chunks), by_doc


def _query_text(case: EvalCase) -> str:
    if case.job_type == "smps_dvt_release":
        return "dead-time ripple input voltage"
    report = parse_panic(str(case.input_payload.get("raw_log", "")))
    text = report.guru_reason or case.target_component
    if report.exccause is not None:
        text = f"{text} EXCCAUSE {report.exccause:#x}"
    return text


def guardrail_decide(
    case: EvalCase,
    repository: InMemoryChunkRepository,
    documents: dict[str, DocumentRecord],
) -> dict[str, Any]:
    """Run one case through the full guardrail stack."""
    rule_hits: list[RuleHit] = []
    parse_incomplete = False
    unknown_codes: list[str] = []

    if case.job_type == "esp32_panic":
        raw_log = str(case.input_payload.get("raw_log", ""))
        report = parse_panic(raw_log)
        parse_incomplete = report.parse_incomplete
        # A log naming a code the corpus does not hold cannot be concluded on:
        # there is no controlled document that could support the attribution.
        known = _known_errata_codes(repository, case.target_component)
        unknown_codes = [
            code for code in extract_errata_codes(raw_log) if code not in known
        ]
    else:
        measurements = case.input_payload.get("measurements", {})
        rule_hits.extend(
            evaluate_dvt(
                measurements if isinstance(measurements, dict) else {},
                _load_dvt_limits(),
            )
        )
        bom_diff = case.input_payload.get("bom_diff", [])
        if isinstance(bom_diff, list):
            rule_hits.extend(
                evaluate_bom_changes(
                    [BomChangeItem.model_validate(item) for item in bom_diff]
                )
            )

    hard_hits = [hit for hit in rule_hits if hit.severity == "hard"]
    fast_path = bool(hard_hits)

    if fast_path:
        hits: list[Any] = []
        has_active_document = True
    else:
        hits = search_chunks(
            repository,
            SearchQuery(
                target_component=case.target_component,
                rev_version=case.rev_version,
                text=_query_text(case),
            ),
        )
        has_active_document = bool(
            repository.active_revisions(target_component=case.target_component)
        )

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
        )
    )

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
    }


def run_evaluation() -> Any:
    """Run every case through the Baseline stub and the Guardrail stack."""
    from services.rd_gate.evals.baseline import baseline_decide
    from services.rd_gate.evals.report import build_report

    repository, documents = _seed_repository()
    outcomes: list[dict[str, Any]] = []

    for case in build_cases():
        guardrail = guardrail_decide(case, repository, documents)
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
