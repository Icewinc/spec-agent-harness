"""Shared input assessment for the online executor and offline evaluation.

Turning a raw job payload into rule hits and a parse verdict happens here and
nowhere else. Both the FastAPI executor and the evaluation runner call
:func:`assess_inputs`, so a rule change lands on both paths at once instead of
diverging between a test suite and production.

Zero IO: thresholds arrive as a :class:`DvtLimits` value object.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from services.rd_gate.domain.bom_rules import (
    BomChangeItem,
    evaluate_bom_changes,
    parse_bom_notes,
)
from services.rd_gate.domain.dvt_rules import DvtLimits, RuleHit, evaluate_dvt
from services.rd_gate.domain.esp32_panic import PanicReport, parse_panic

JobType = Literal["esp32_panic", "smps_dvt_release"]


DEFAULT_DVT_QUERY = "dead-time ripple input voltage"


class Assessment(BaseModel):
    """Deterministic assessment of a job payload before retrieval."""

    rule_hits: list[RuleHit] = Field(default_factory=list)
    parse_incomplete: bool = False
    panic_report: PanicReport | None = None
    query_text: str = ""


def assess_inputs(
    job_type: str,
    input_payload: dict[str, Any],
    limits: DvtLimits,
) -> Assessment:
    """Return rule hits, the parse verdict and a retrieval query for a payload.

    The query is the whole log rather than just the exception reason: errata
    text overlaps with the full log (register names, fault descriptions), and
    using only ``guru_reason`` loses recall to the keyword channel.
    """
    if job_type == "esp32_panic":
        raw_log = str(input_payload.get("raw_log", ""))
        report = parse_panic(raw_log)
        query = f"{report.guru_reason or ''} {raw_log}".strip()
        # An empty log still needs a non-empty search string; the incomplete
        # parse will force FALLBACK regardless of what it returns.
        return Assessment(
            parse_incomplete=report.parse_incomplete,
            panic_report=report,
            query_text=query or "esp32 panic log",
        )

    rule_hits: list[RuleHit] = []
    parse_incomplete = False
    measurements = input_payload.get("measurements", {})
    rule_hits.extend(
        evaluate_dvt(measurements if isinstance(measurements, dict) else {}, limits)
    )

    changes: list[BomChangeItem] = []
    bom_diff = input_payload.get("bom_diff", [])
    if isinstance(bom_diff, list):
        changes.extend(BomChangeItem.model_validate(item) for item in bom_diff)

    bom_notes = input_payload.get("bom_notes")
    if bom_notes is not None:
        if not isinstance(bom_notes, list):
            parse_incomplete = True
        elif bom_notes:
            string_notes = [note for note in bom_notes if isinstance(note, str)]
            if len(string_notes) != len(bom_notes):
                parse_incomplete = True
            note_result = parse_bom_notes(string_notes)
            changes.extend(note_result.changes)
            if note_result.unresolved_indices:
                parse_incomplete = True

    if changes:
        rule_hits.extend(evaluate_bom_changes(changes))

    return Assessment(
        rule_hits=rule_hits,
        parse_incomplete=parse_incomplete,
        query_text=DEFAULT_DVT_QUERY,
    )
