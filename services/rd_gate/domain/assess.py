"""Shared input assessment for the online executor and offline evaluation.

Turning a raw job payload into rule hits and a parse verdict happens here and
nowhere else. Both the FastAPI executor and the evaluation runner call
:func:`assess_inputs`, so a rule change lands on both paths at once instead of
diverging between a test suite and production.

Zero IO: thresholds arrive as a :class:`DvtLimits` value object.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field

from services.rd_gate.domain.bom_rules import (
    BomChangeItem,
    Criticality,
    evaluate_bom_changes,
    parse_bom_notes,
)
from services.rd_gate.domain.dvt_rules import DvtLimits, RuleHit, evaluate_dvt
from services.rd_gate.domain.esp32_panic import PanicReport, parse_panic

JobType = Literal["esp32_panic", "smps_dvt_release"]


DEFAULT_DVT_QUERY = "dead-time ripple input voltage"

_CRITICALITY_RANK: dict[Criticality, int] = {
    "standard": 0,
    "key": 1,
    "safety": 2,
}


class Assessment(BaseModel):
    """Deterministic assessment of a job payload before retrieval."""

    rule_hits: list[RuleHit] = Field(default_factory=list)
    parse_incomplete: bool = False
    panic_report: PanicReport | None = None
    query_text: str = ""


@dataclass(frozen=True)
class PayloadBomChanges:
    """Deduplicated BOM substitutions plus the payload parse verdict."""

    changes: list[BomChangeItem]
    parse_incomplete: bool


def _change_key(change: BomChangeItem) -> tuple[str, str, str]:
    return (
        change.refdes.strip().upper(),
        change.old_part_number.strip().upper(),
        change.new_part_number.strip().upper(),
    )


def _merge_duplicate(
    existing: BomChangeItem,
    incoming: BomChangeItem,
) -> BomChangeItem:
    """Fill gaps in the retained entry and keep the highest criticality."""
    updates: dict[str, Any] = {}
    if (
        _CRITICALITY_RANK[incoming.criticality]
        > _CRITICALITY_RANK[existing.criticality]
    ):
        updates["criticality"] = incoming.criticality
    if (
        existing.old_voltage_rating_v is None
        and incoming.old_voltage_rating_v is not None
    ):
        updates["old_voltage_rating_v"] = incoming.old_voltage_rating_v
    if (
        existing.new_voltage_rating_v is None
        and incoming.new_voltage_rating_v is not None
    ):
        updates["new_voltage_rating_v"] = incoming.new_voltage_rating_v
    if existing.old_tolerance_pct is None and incoming.old_tolerance_pct is not None:
        updates["old_tolerance_pct"] = incoming.old_tolerance_pct
    if existing.new_tolerance_pct is None and incoming.new_tolerance_pct is not None:
        updates["new_tolerance_pct"] = incoming.new_tolerance_pct
    if not existing.alternates and incoming.alternates:
        updates["alternates"] = list(incoming.alternates)
    if not updates:
        return existing
    return existing.model_copy(update=updates)


def collect_payload_changes(input_payload: Mapping[str, Any]) -> PayloadBomChanges:
    """Merge ``bom_diff`` and parseable ``bom_notes`` into unique changes.

    A substitution present in both sources is evaluated once. The first
    occurrence (structured ``bom_diff`` before notes) supplies the other
    fields; a duplicate fills any missing voltage/tolerance/alternates and
    upgrades criticality, so a note can never be suppressed by a sparser
    structured entry.
    """
    parse_incomplete = False
    changes: list[BomChangeItem] = []
    index_by_key: dict[tuple[str, str, str], int] = {}

    def _append(change: BomChangeItem) -> None:
        key = _change_key(change)
        existing_index = index_by_key.get(key)
        if existing_index is None:
            index_by_key[key] = len(changes)
            changes.append(change)
            return
        changes[existing_index] = _merge_duplicate(changes[existing_index], change)

    bom_diff = input_payload.get("bom_diff", [])
    if isinstance(bom_diff, list):
        for item in bom_diff:
            _append(BomChangeItem.model_validate(item))

    bom_notes = input_payload.get("bom_notes")
    if bom_notes is not None:
        if not isinstance(bom_notes, list):
            parse_incomplete = True
        elif bom_notes:
            string_notes = [note for note in bom_notes if isinstance(note, str)]
            if len(string_notes) != len(bom_notes):
                parse_incomplete = True
            note_result = parse_bom_notes(string_notes)
            for change in note_result.changes:
                _append(change)
            if note_result.unresolved_indices:
                parse_incomplete = True

    return PayloadBomChanges(changes=changes, parse_incomplete=parse_incomplete)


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
    measurements = input_payload.get("measurements", {})
    rule_hits.extend(
        evaluate_dvt(measurements if isinstance(measurements, dict) else {}, limits)
    )

    payload_changes = collect_payload_changes(input_payload)
    if payload_changes.changes:
        rule_hits.extend(evaluate_bom_changes(payload_changes.changes))

    return Assessment(
        rule_hits=rule_hits,
        parse_incomplete=payload_changes.parse_incomplete,
        query_text=DEFAULT_DVT_QUERY,
    )
