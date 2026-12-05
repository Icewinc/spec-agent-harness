"""Deterministic tri-state release gate.

The decision is one of ``PASS`` / ``NEEDS_REVIEW`` / ``FALLBACK``, derived
entirely from boolean and integer facts. There is deliberately no confidence
float: a model-reported probability must never decide whether hardware ships.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field

from services.rd_gate.domain.dvt_rules import RuleHit


class Decision(StrEnum):
    """The three possible gate outcomes."""

    PASS = "PASS"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    FALLBACK = "FALLBACK"


class GateInput(BaseModel):
    """Deterministic facts the gate reasons over.

    No field carries a subjective score or probability.
    """

    rule_hits: list[RuleHit] = Field(default_factory=list)
    evidence_count: int = Field(ge=0)
    has_page_anchors: bool
    has_active_document: bool
    parse_incomplete: bool
    release_action: bool
    fast_path_available: bool = False
    unknown_errata_codes: list[str] = Field(default_factory=list)
    synthesis_degraded: bool = False


class GateDecision(BaseModel):
    """A gate outcome with the reasons that produced it."""

    decision: Decision
    reasons: list[str] = Field(default_factory=list)
    fast_path: bool = False


MIN_EVIDENCE = 2


def decide(gate_input: GateInput) -> GateDecision:
    """Return the tri-state decision for the supplied facts."""
    hard_hits = [hit for hit in gate_input.rule_hits if hit.severity == "hard"]
    warn_hits = [hit for hit in gate_input.rule_hits if hit.severity == "warn"]

    fallback_reasons: list[str] = []
    if gate_input.parse_incomplete:
        fallback_reasons.append("input parsing is incomplete")
    for hit in hard_hits:
        fallback_reasons.append(f"hard rule hit: {hit.rule_id}")
    if not gate_input.has_active_document:
        fallback_reasons.append("no active controlled document for the target version")
    if not gate_input.has_page_anchors:
        fallback_reasons.append("no valid page anchor in the cited evidence")
    for code in gate_input.unknown_errata_codes:
        fallback_reasons.append(
            f"errata code {code} is not in the controlled corpus, so no document "
            f"can support a conclusion about it"
        )
    if gate_input.synthesis_degraded:
        fallback_reasons.append(
            "model output failed schema validation, so no validated conclusion exists"
        )

    if fallback_reasons:
        # A hard red line is a deterministic verdict, so the gate can answer
        # without consulting a model.
        return GateDecision(
            decision=Decision.FALLBACK,
            reasons=fallback_reasons,
            fast_path=bool(hard_hits) or gate_input.fast_path_available,
        )

    review_reasons: list[str] = []
    for hit in warn_hits:
        review_reasons.append(f"warning rule hit: {hit.rule_id}")
    if gate_input.evidence_count < MIN_EVIDENCE:
        review_reasons.append(
            f"only {gate_input.evidence_count} valid controlled evidence item(s)"
        )
    if gate_input.release_action:
        review_reasons.append("release action requires human sign-off")

    if review_reasons:
        return GateDecision(decision=Decision.NEEDS_REVIEW, reasons=review_reasons)

    return GateDecision(decision=Decision.PASS, reasons=[])
