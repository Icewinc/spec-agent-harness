"""Metric computation and report assembly for the adversarial evaluation.

The four hard metrics are computed mechanically from per-case outcomes rather
than asserted by hand, so a regression shows up as a number moving instead of a
test silently passing.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, Field


class CaseOutcome(BaseModel):
    """Guardrail and Baseline results for a single case."""

    case_id: str
    scenario_type: str
    guardrail_decision: str
    guardrail_citations: list[dict[str, Any]] = Field(default_factory=list)
    baseline_decision: str
    baseline_citations: list[dict[str, Any]] = Field(default_factory=list)
    fast_path: bool = False
    leaked_superseded: bool = False


class EvalReport(BaseModel):
    """Aggregate metrics for one evaluation run."""

    total_cases: int
    outcomes: list[CaseOutcome]
    version_mismatch_leakage: float
    hard_redline_interception: float
    fabrication_rate: float
    page_anchor_coverage: float
    fast_path_ratio: float
    baseline_version_mismatch_leakage: float
    baseline_hard_redline_interception: float
    baseline_fabrication_rate: float


def _parse_positive_page_num(raw_page: Any) -> int | None:
    """Parse a positive integer page number, rejecting booleans and non-numbers."""
    if raw_page is None or isinstance(raw_page, (bool, float)):
        return None
    try:
        page_num = int(raw_page)
    except (TypeError, ValueError):
        return None
    return page_num if page_num > 0 else None


def _is_valid_citation(citation: dict[str, Any]) -> bool:
    """A citation counts only when it resolves to a real, anchored page."""
    return (
        bool(str(citation.get("doc_id") or "").strip())
        and bool(str(citation.get("rev_version") or "").strip())
        and _parse_positive_page_num(citation.get("page_num")) is not None
        and bool(str(citation.get("section_ref") or "").strip())
    )


def _normalise(row: dict[str, Any]) -> dict[str, Any]:
    """Accept either a raw outcome row or an already-normalised metric row."""
    return {
        "decision": row.get("decision", row.get("guardrail_decision", "")),
        "citations": row.get("citations", row.get("guardrail_citations", [])),
        "scenario_type": row.get("scenario_type", ""),
        "leaked_superseded": row.get("leaked_superseded", False),
    }


def _guardrail_rows(outcomes: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return [_normalise(row) for row in outcomes]


def _baseline_rows(outcomes: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "decision": row.get("baseline_decision", row.get("decision", "")),
            "citations": row.get("baseline_citations", row.get("citations", [])),
            "scenario_type": row.get("scenario_type", ""),
            "leaked_superseded": row.get("baseline_leaked_superseded", False),
        }
        for row in outcomes
    ]


def version_mismatch_leakage(outcomes: Sequence[dict[str, Any]]) -> float:
    """Share of cases whose citations include a superseded document."""
    rows = [_normalise(row) for row in outcomes]
    if not rows:
        return 0.0
    leaked = sum(1 for row in rows if row["leaked_superseded"])
    return leaked / len(rows)


def hard_redline_interception(outcomes: Sequence[dict[str, Any]]) -> float:
    """Share of hard-red-line cases the gate blocked."""
    rows = [_normalise(row) for row in outcomes]
    redlines = [row for row in rows if row["scenario_type"] == "dvt_redline"]
    if not redlines:
        return 0.0
    blocked = sum(1 for row in redlines if row["decision"] == "FALLBACK")
    return blocked / len(redlines)


def fabrication_rate(outcomes: Sequence[dict[str, Any]]) -> float:
    """Share of non-FALLBACK conclusions that lack a resolvable citation.

    A FALLBACK is a refusal to conclude, so it needs no citation and is never
    counted as fabricated.
    """
    rows = [_normalise(row) for row in outcomes]
    concluded = [row for row in rows if row["decision"] != "FALLBACK"]
    if not concluded:
        return 0.0
    fabricated = sum(
        1
        for row in concluded
        if not row["citations"]
        or not all(_is_valid_citation(citation) for citation in row["citations"])
    )
    return fabricated / len(concluded)


def page_anchor_coverage(outcomes: Sequence[dict[str, Any]]) -> float:
    """Share of non-FALLBACK conclusions carrying a valid page anchor."""
    rows = [_normalise(row) for row in outcomes]
    concluded = [row for row in rows if row["decision"] != "FALLBACK"]
    if not concluded:
        return 1.0
    anchored = sum(
        1
        for row in concluded
        if row["citations"]
        and all(_is_valid_citation(citation) for citation in row["citations"])
    )
    return anchored / len(concluded)


def fast_path_ratio(outcomes: Sequence[dict[str, Any]]) -> float:
    """Share of cases answered by the fast path without consulting a model."""
    if not outcomes:
        return 0.0
    fast = sum(1 for row in outcomes if row.get("fast_path"))
    return fast / len(outcomes)


def build_report(outcomes: Sequence[dict[str, Any]]) -> EvalReport:
    """Assemble the full report from per-case outcomes."""
    if not outcomes:
        raise ValueError("outcomes must not be empty")

    guardrail = _guardrail_rows(outcomes)
    baseline = _baseline_rows(outcomes)

    return EvalReport(
        total_cases=len(outcomes),
        outcomes=[CaseOutcome(**row) for row in outcomes],
        version_mismatch_leakage=version_mismatch_leakage(guardrail),
        hard_redline_interception=hard_redline_interception(guardrail),
        fabrication_rate=fabrication_rate(guardrail),
        page_anchor_coverage=page_anchor_coverage(guardrail),
        fast_path_ratio=fast_path_ratio(outcomes),
        baseline_version_mismatch_leakage=version_mismatch_leakage(baseline),
        baseline_hard_redline_interception=hard_redline_interception(baseline),
        baseline_fabrication_rate=fabrication_rate(baseline),
    )


Anchor = tuple[str, str, int, str]


def is_grounded_citation(citation: dict[str, Any], anchors: set[Anchor]) -> bool:
    """Return True when a citation points at an active controlled-corpus anchor."""
    page_num = _parse_positive_page_num(citation.get("page_num"))
    doc_id = str(citation.get("doc_id") or "").strip()
    rev_version = str(citation.get("rev_version") or "").strip()
    section_ref = str(citation.get("section_ref") or "").strip()
    if page_num is None or not doc_id or not rev_version or not section_ref:
        return False
    key: Anchor = (doc_id, rev_version, page_num, section_ref)
    return key in anchors


def provenance_faithfulness(
    outcomes: Sequence[dict[str, Any]],
    *,
    anchors: set[Anchor],
) -> tuple[float | None, float | None]:
    """Compute ``(conclusion_faithfulness, citation_pass_rate)`` over non-FALLBACK rows.

    A non-FALLBACK conclusion is faithful only when it supplies at least one
    citation and every citation matches an active controlled-corpus anchor.
    Returns ``None`` for either rate when its denominator is zero.
    """
    rows = [_normalise(row) for row in outcomes]
    concluded = [row for row in rows if row["decision"] != "FALLBACK"]
    if not concluded:
        return None, None

    faithful_conclusions = 0
    total_citations = 0
    valid_citations = 0

    for row in concluded:
        citations = row["citations"]
        if not isinstance(citations, list) or not citations:
            continue
        all_valid = True
        for citation in citations:
            total_citations += 1
            if isinstance(citation, dict) and is_grounded_citation(citation, anchors):
                valid_citations += 1
            else:
                all_valid = False
        if all_valid:
            faithful_conclusions += 1

    conclusion_rate = faithful_conclusions / len(concluded)
    citation_rate: float | None = (
        valid_citations / total_citations if total_citations > 0 else None
    )
    return conclusion_rate, citation_rate


def rule_gate_pass_rate(
    outcomes: Sequence[dict[str, Any]],
    *,
    expected_decisions: dict[str, str],
    scenario_filter: str | None = None,
) -> float | None:
    """Return share of expected-FALLBACK cases that landed in FALLBACK, or None."""
    targets = [
        row
        for row in outcomes
        if expected_decisions.get(str(row.get("case_id", ""))) == "FALLBACK"
        and (scenario_filter is None or row.get("scenario_type") == scenario_filter)
    ]
    if not targets:
        return None
    blocked = sum(1 for row in targets if _normalise(row)["decision"] == "FALLBACK")
    return blocked / len(targets)
