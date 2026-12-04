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


def _is_valid_citation(citation: dict[str, Any]) -> bool:
    """A citation counts only when it resolves to a real, anchored page."""
    return (
        bool(citation.get("doc_id"))
        and bool(citation.get("rev_version"))
        and int(citation.get("page_num", 0)) > 0
        and bool(citation.get("section_ref"))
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
