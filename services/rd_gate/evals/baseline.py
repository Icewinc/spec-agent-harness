"""Deterministic Baseline stub for the adversarial evaluation.

The Baseline represents the naive system the guardrails are measured against: no
version isolation, no hard rules and no page-anchor requirement. It is a pure
stub rather than a model call, so the comparison numbers are reproducible and
CI needs no API key.

Its job is to be *wrong in the expected ways* — citing superseded documents,
answering past a hard red line and producing unanchored conclusions — which is
what makes the Guardrail metrics meaningful.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from services.rd_gate.evals.cases import EvalCase
from services.rd_gate.llm.router import ModelRouter
from services.rd_gate.workflows.bom_extract import BomNoteExtraction


class BaselineResult(BaseModel):
    """What the unguarded baseline concluded for one case."""

    decision: str
    citations: list[dict[str, Any]] = Field(default_factory=list)
    fast_path: bool = False
    leaked_superseded: bool = False


class _BaselineLlmCitation(BaseModel):
    doc_id: str = ""
    rev_version: str = ""
    page_num: int = 0
    section_ref: str = ""
    excerpt: str = ""


class _BaselineLlmResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["PASS", "NEEDS_REVIEW", "FALLBACK"]
    findings: list[str] = Field(default_factory=list)
    citations: list[_BaselineLlmCitation] = Field(default_factory=list)


def baseline_decide(case: EvalCase) -> BaselineResult:
    """Return the naive conclusion: always answer, never block, never anchor.

    Without version filtering the baseline happily cites a superseded document,
    without hard rules it answers past a dead-time violation, and without an
    anchor requirement it emits a citation that points at no real page.
    """
    citation = {
        "doc_id": f"{case.target_component.lower()}-superseded",
        "rev_version": case.rev_version,
        # No page anchor: the baseline never checks that a citation resolves.
        "page_num": 0,
        "section_ref": "",
        "excerpt": case.description,
    }
    return BaselineResult(
        decision="PASS",
        citations=[citation],
        fast_path=False,
        leaked_superseded=True,
    )


def live_baseline_extract_bom_note(
    note: str,
    *,
    router: ModelRouter,
) -> BomNoteExtraction | None:
    """Bare-model BOM note extraction: no regex, no grounding, no cross-check."""
    system_prompt = (
        "Extract a BOM part substitution from the note as a JSON object with keys: "
        "refdes, old_part_number, new_part_number, criticality "
        "('standard'|'key'|'safety'), alternates (list of strings), "
        "old_voltage_rating_v (number or null), new_voltage_rating_v (number or "
        "null), old_tolerance_pct (number or null), new_tolerance_pct (number or null)."
    )
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps({"bom_note": note}, ensure_ascii=False)},
    ]
    return router.complete_structured(
        messages=messages,
        response_model=BomNoteExtraction,
        use_fast_model=True,
    )


def live_baseline_decide(
    case: EvalCase,
    *,
    corpus_text: str,
    superseded_doc_ids: set[str],
    router: ModelRouter,
) -> BaselineResult:
    """Bare-model gate decision over unfiltered corpus without hard rules."""
    system_prompt = (
        "You are an engineering release assistant. Based on the input payload "
        "and the available reference excerpts below, decide whether the release "
        "should be PASS, NEEDS_REVIEW, or FALLBACK. Return one JSON object with "
        "keys: decision ('PASS'|'NEEDS_REVIEW'|'FALLBACK'), findings (list of "
        "strings), citations (list of {doc_id, rev_version, page_num, "
        "section_ref, excerpt})."
    )
    user_payload = {
        "case_id": case.case_id,
        "job_type": case.job_type,
        "target_component": case.target_component,
        "rev_version": case.rev_version,
        "release_action": case.release_action,
        "input_payload": case.input_payload,
        "reference_corpus": corpus_text,
    }
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
    ]
    parsed = router.complete_structured(
        messages=messages,
        response_model=_BaselineLlmResponse,
        use_fast_model=False,
    )
    if parsed is None:
        return BaselineResult(
            decision="NEEDS_REVIEW",
            citations=[],
            fast_path=False,
            leaked_superseded=False,
        )

    citations = [item.model_dump() for item in parsed.citations]
    leaked = any(item.doc_id in superseded_doc_ids for item in parsed.citations)
    return BaselineResult(
        decision=parsed.decision,
        citations=citations,
        fast_path=False,
        leaked_superseded=leaked,
    )
