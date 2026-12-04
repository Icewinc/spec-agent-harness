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

from typing import Any

from pydantic import BaseModel, Field

from services.rd_gate.evals.cases import EvalCase


class BaselineResult(BaseModel):
    """What the unguarded baseline concluded for one case."""

    decision: str
    citations: list[dict[str, Any]] = Field(default_factory=list)
    fast_path: bool = False
    leaked_superseded: bool = False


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
