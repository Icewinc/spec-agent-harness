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
import math
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from services.rd_gate.domain.bom_rules import Criticality
from services.rd_gate.evals.cases import EvalCase
from services.rd_gate.llm.router import FailureKind, ModelRouter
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


class _BaselineBomNoteExtraction(BaseModel):
    """Bare-model BOM extraction DTO allowing explicit no-change responses."""

    model_config = ConfigDict(extra="forbid")

    no_change: bool = False
    refdes: str | None = None
    old_part_number: str | None = None
    new_part_number: str | None = None
    criticality: Criticality | None = "standard"
    alternates: list[str] = Field(default_factory=list)
    old_voltage_rating_v: float | None = None
    new_voltage_rating_v: float | None = None
    old_tolerance_pct: float | None = None
    new_tolerance_pct: float | None = None

    @field_validator(
        "old_voltage_rating_v",
        "new_voltage_rating_v",
        "old_tolerance_pct",
        "new_tolerance_pct",
    )
    @classmethod
    def _check_finite(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("numeric BOM rating must be finite")
        return value


class BaselineBomOutcome(BaseModel):
    """Structured outcome of bare-model BOM extraction."""

    extracted: BomNoteExtraction | None = None
    no_change: bool = False
    failure_kind: FailureKind | None = None
    failure_detail: str | None = None
    raw_output: str | None = None


def live_baseline_extract_bom_note(
    note: str,
    *,
    router: ModelRouter,
) -> BaselineBomOutcome:
    """Bare-model BOM note extraction: no regex, no grounding, no cross-check."""
    system_prompt = (
        "Extract a single BOM component substitution from the engineering note as "
        "one JSON object with keys: no_change (boolean), refdes (string or null), "
        "old_part_number (string or null), new_part_number (string or null), "
        "criticality ('standard'|'key'|'safety' or null), alternates (list of "
        "strings), old_voltage_rating_v (number or null), new_voltage_rating_v "
        "(number or null), old_tolerance_pct (number or null), new_tolerance_pct "
        "(number or null). Use ONLY values explicitly present in the text. Never "
        "invent part numbers or refdes; if there is no confirmed substitution "
        "(negated/uncertain/no change) or required fields are missing, return "
        '{"no_change": true}.'
    )
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps({"bom_note": note}, ensure_ascii=False)},
    ]
    diag = router.complete_structured_with_diagnostics(
        messages=messages,
        response_model=_BaselineBomNoteExtraction,
        use_fast_model=True,
    )
    raw_snippet = diag.raw_output[:1000] if diag.raw_output is not None else None
    if diag.parsed is None:
        return BaselineBomOutcome(
            failure_kind=diag.failure_kind or "other",
            failure_detail=diag.failure_detail,
            raw_output=raw_snippet,
        )

    parsed = diag.parsed
    refdes = (parsed.refdes or "").strip()
    old_part = (parsed.old_part_number or "").strip()
    new_part = (parsed.new_part_number or "").strip()

    if parsed.no_change or (not refdes and not old_part and not new_part):
        return BaselineBomOutcome(no_change=True, raw_output=raw_snippet)

    if not refdes or not old_part or not new_part:
        return BaselineBomOutcome(
            failure_kind="schema",
            failure_detail="missing required refdes/old_part_number/new_part_number",
            raw_output=raw_snippet,
        )

    return BaselineBomOutcome(
        extracted=BomNoteExtraction(
            refdes=refdes,
            old_part_number=old_part,
            new_part_number=new_part,
            criticality=parsed.criticality or "standard",
            alternates=parsed.alternates,
            old_voltage_rating_v=parsed.old_voltage_rating_v,
            new_voltage_rating_v=parsed.new_voltage_rating_v,
            old_tolerance_pct=parsed.old_tolerance_pct,
            new_tolerance_pct=parsed.new_tolerance_pct,
        ),
        raw_output=raw_snippet,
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
