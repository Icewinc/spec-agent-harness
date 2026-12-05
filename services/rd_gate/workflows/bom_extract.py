"""Dirty BOM note extraction: deterministic regex first, fast LLM fallback.

Follows the three-tier Occam rule:
1. Deterministic classification and regex extraction run first via
   :func:`classify_bom_note` and :func:`parse_bom_notes`.
2. ``no_change`` and ``uncertain`` remarks never reach an LLM: ``no_change``
   resolves deterministically without emitting a change, while ``uncertain``
   fails closed (``degraded=True`` -> ``FALLBACK``).
3. Only ``unparseable`` remarks with affirmative change intent route to
   ``model_fast`` in ``openai_compatible`` mode, and every returned field
   (intent, refdes, part tokens, old/new direction, criticality, alternates,
   electrical pairs) must pass deterministic grounding.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from services.rd_gate.domain.bom_rules import (
    BomChangeItem,
    Criticality,
    classify_bom_note,
    extract_candidate_part_numbers,
    extract_note_electrical_matches,
    extract_note_refdes,
    has_change_intent,
    parse_bom_notes,
    resolve_note_criticality,
    resolve_note_direction,
)
from services.rd_gate.llm.router import OPENAI_MODE, FailureKind, ModelRouter

_ALTERNATE_CONTEXT_RE = re.compile(
    r"备选|可选|白名单|允许替代|替代料|替代型号|备用料|可替代|允许代用|"
    r"approved|alternate|whitelist",
    re.IGNORECASE,
)


class BomNoteExtraction(BaseModel):
    """Structured BOM substitution schema returned by ``model_fast``."""

    model_config = ConfigDict(extra="forbid")

    refdes: str = Field(min_length=1)
    old_part_number: str = Field(min_length=1)
    new_part_number: str = Field(min_length=1)
    criticality: Criticality = "standard"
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


class BomExtractEvent(BaseModel):
    """Audit payload persisted for each note processed in ``PARSE_INPUT``."""

    stage: Literal["bom_extract"] = "bom_extract"
    note_index: int
    extractor: Literal["regex", "llm", "invalid"]
    resolved: bool
    degraded: bool
    action: Literal["change", "no_change", "uncertain", "unparseable", "invalid"]


class BomExtractionOutcome(BaseModel):
    """Combined regex + LLM extraction result for a list of BOM notes."""

    changes: list[BomChangeItem] = Field(default_factory=list)
    unresolved_indices: list[int] = Field(default_factory=list)
    degraded: bool = False
    events: list[BomExtractEvent] = Field(default_factory=list)
    failure_kinds: dict[int, FailureKind] = Field(default_factory=dict)
    failure_details: dict[int, str] = Field(default_factory=dict)
    raw_outputs: dict[int, str] = Field(default_factory=dict)


def _check_float_value(value: float | None, *, label: str, positive_only: bool) -> None:
    if value is None:
        return
    if not math.isfinite(value):
        raise ValueError(f"{label} must be finite")
    if positive_only and value <= 0:
        raise ValueError(f"{label} must be positive")
    if not positive_only and value < 0:
        raise ValueError(f"{label} must be non-negative")


def _resolve_electrical_pair(
    note_matches: list[tuple[int, float]],
    model_old: float | None,
    model_new: float | None,
    *,
    label: str,
    positive_only: bool,
    reversed_part_order: bool,
    later_part_end: int,
) -> tuple[float | None, float | None]:
    _check_float_value(model_old, label=f"old_{label}", positive_only=positive_only)
    _check_float_value(model_new, label=f"new_{label}", positive_only=positive_only)

    if not note_matches:
        if model_old is not None or model_new is not None:
            raise ValueError(f"model fabricated {label} not present in note")
        return None, None

    if len(note_matches) != 2:
        raise ValueError(f"unpaired or ambiguous {label} values in note")

    (pos0, val0), (_, val1) = note_matches
    note_values = [val0, val1]

    def _matches_any(candidate: float) -> bool:
        return any(
            math.isclose(candidate, item, rel_tol=1e-9, abs_tol=1e-9)
            for item in note_values
        )

    if model_old is not None and not _matches_any(model_old):
        raise ValueError(f"model fabricated old_{label} value")
    if model_new is not None and not _matches_any(model_new):
        raise ValueError(f"model fabricated new_{label} value")
    if (
        model_old is not None
        and model_new is not None
        and sorted((model_old, model_new)) != sorted(note_values)
    ):
        raise ValueError(f"model {label} pair does not match note values")

    # Authoritative deterministic pair: model omission or order cannot bypass rules.
    if reversed_part_order and pos0 < later_part_end:
        return val1, val0
    return val0, val1


def _ground_and_normalise(note: str, extracted: BomNoteExtraction) -> BomChangeItem:
    classification = classify_bom_note(note)
    if classification in {"no_change", "uncertain"} or not has_change_intent(note):
        raise ValueError("note does not express an affirmative change intent")

    refdes = extracted.refdes.strip()
    old_part = extracted.old_part_number.strip()
    new_part = extracted.new_part_number.strip()
    if not refdes or not old_part or not new_part:
        raise ValueError(
            "refdes, old_part_number and new_part_number must be non-blank"
        )
    if old_part.lower() == new_part.lower():
        raise ValueError("old_part_number and new_part_number must differ")

    note_refdes = {item.lower() for item in extract_note_refdes(note)}
    if refdes.lower() not in note_refdes:
        raise ValueError("extracted refdes does not match a refdes token in note")

    note_parts = extract_candidate_part_numbers(note)
    part_index_by_lower: dict[str, int] = {}
    for idx, token in enumerate(note_parts):
        part_index_by_lower.setdefault(token.lower(), idx)

    old_lower = old_part.lower()
    new_lower = new_part.lower()
    if old_lower not in part_index_by_lower:
        raise ValueError("extracted old_part_number is not an exact part token in note")
    if new_lower not in part_index_by_lower:
        raise ValueError("extracted new_part_number is not an exact part token in note")

    if resolve_note_direction(note, old_part, new_part) != "old_to_new":
        raise ValueError(
            "extracted old/new part order does not match deterministic note direction"
        )

    crit_resolution = resolve_note_criticality(note)
    if crit_resolution.status == "ambiguous":
        raise ValueError("note contains negated or conflicting criticality")
    if crit_resolution.status == "resolved":
        if extracted.criticality != crit_resolution.value:
            raise ValueError("model criticality disagrees with note criticality")
    elif extracted.criticality != "standard":
        raise ValueError("model invented criticality not declared in note")

    cleaned_alts: list[str] = []
    for alt in extracted.alternates:
        token = alt.strip()
        if not token:
            raise ValueError("alternates must not contain blank entries")
        token_lower = token.lower()
        if token_lower not in part_index_by_lower:
            raise ValueError("alternate is not an exact part token in note")
        if token_lower in {old_lower, new_lower}:
            raise ValueError(
                "alternates must not contain old_part_number or new_part_number"
            )
        cleaned_alts.append(token)
    if cleaned_alts and not _ALTERNATE_CONTEXT_RE.search(note):
        raise ValueError("note does not declare an approved alternates list")

    voltages, tolerances = extract_note_electrical_matches(note)
    old_match = re.search(
        rf"(?<![A-Za-z0-9._/-]){re.escape(old_part)}(?![A-Za-z0-9._/-])",
        note,
        re.IGNORECASE,
    )
    new_match = re.search(
        rf"(?<![A-Za-z0-9._/-]){re.escape(new_part)}(?![A-Za-z0-9._/-])",
        note,
        re.IGNORECASE,
    )
    later_end = max(
        old_match.end() if old_match else 0,
        new_match.end() if new_match else 0,
    )
    reversed_order = part_index_by_lower[old_lower] > part_index_by_lower[new_lower]

    old_voltage, new_voltage = _resolve_electrical_pair(
        voltages,
        extracted.old_voltage_rating_v,
        extracted.new_voltage_rating_v,
        label="voltage_rating_v",
        positive_only=True,
        reversed_part_order=reversed_order,
        later_part_end=later_end,
    )
    old_tolerance, new_tolerance = _resolve_electrical_pair(
        tolerances,
        extracted.old_tolerance_pct,
        extracted.new_tolerance_pct,
        label="tolerance_pct",
        positive_only=False,
        reversed_part_order=reversed_order,
        later_part_end=later_end,
    )

    return BomChangeItem(
        refdes=refdes,
        criticality=extracted.criticality,
        old_part_number=old_part,
        new_part_number=new_part,
        alternates=cleaned_alts,
        old_voltage_rating_v=old_voltage,
        new_voltage_rating_v=new_voltage,
        old_tolerance_pct=old_tolerance,
        new_tolerance_pct=new_tolerance,
    )


def _build_extraction_messages(note: str) -> list[dict[str, str]]:
    system_prompt = (
        "Extract a single BOM component substitution from the engineering note as "
        "one JSON object with keys: refdes, old_part_number, new_part_number, "
        "criticality ('standard'|'key'|'safety'), alternates (list of strings), "
        "old_voltage_rating_v (number or null), new_voltage_rating_v (number or "
        "null), old_tolerance_pct (number or null), new_tolerance_pct (number or "
        "null). Use ONLY values explicitly present in the text. Never invent "
        "part numbers or refdes. An unrelated inventory, approved-alternate, or "
        "context part number is not the substitution pair: identify the refdes "
        "and the one explicit old/new substitution pair, and ignore extra tokens "
        "when the direction is clear. If the refdes and that pair are present but "
        "optional ratings or criticality are absent, return the minimal parsable "
        "object (refdes, old_part_number, new_part_number, criticality plus "
        "empty optional fields) instead of {}. Use JSON null for every missing "
        "optional numeric field; do not omit those keys. Return {} only when "
        "the refdes or the substitution pair cannot be identified unambiguously."
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps({"bom_note": note}, ensure_ascii=False)},
    ]


def extract_bom_notes(
    notes: Sequence[object],
    *,
    router: ModelRouter,
) -> BomExtractionOutcome:
    """Extract structured BOM changes from free-text notes.

    Runs deterministic classification and regex parsing first. ``no_change``
    and ``uncertain`` notes never call the LLM. Only ``unparseable`` notes are
    sent to ``model_fast`` when ``router.settings.mode`` is
    ``openai_compatible``.
    """
    if not notes:
        return BomExtractionOutcome()

    string_notes = [note if isinstance(note, str) else "" for note in notes]
    regex_result = parse_bom_notes(string_notes)

    resolved_items: dict[int, BomChangeItem] = dict(regex_result.resolved_by_index)
    unresolved: list[int] = []
    events: list[BomExtractEvent] = []
    failure_kinds: dict[int, FailureKind] = {}
    failure_details: dict[int, str] = {}
    raw_outputs: dict[int, str] = {}
    overall_degraded = False

    is_live = router.settings.mode == OPENAI_MODE

    for index, raw_note in enumerate(notes):
        if not isinstance(raw_note, str) or not raw_note.strip():
            unresolved.append(index)
            overall_degraded = True
            failure_kinds[index] = "other"
            failure_details[index] = "blank or non-string BOM note"
            events.append(
                BomExtractEvent(
                    note_index=index,
                    extractor="invalid",
                    resolved=False,
                    degraded=True,
                    action="invalid",
                )
            )
            continue

        classification = classify_bom_note(raw_note)

        if classification == "change" and index in resolved_items:
            events.append(
                BomExtractEvent(
                    note_index=index,
                    extractor="regex",
                    resolved=True,
                    degraded=False,
                    action="change",
                )
            )
            continue

        if classification == "no_change":
            resolved_items.pop(index, None)
            events.append(
                BomExtractEvent(
                    note_index=index,
                    extractor="regex",
                    resolved=True,
                    degraded=False,
                    action="no_change",
                )
            )
            continue

        if classification == "uncertain":
            resolved_items.pop(index, None)
            unresolved.append(index)
            overall_degraded = True
            failure_kinds[index] = "other"
            failure_details[index] = "uncertain BOM remark fails closed"
            events.append(
                BomExtractEvent(
                    note_index=index,
                    extractor="regex",
                    resolved=False,
                    degraded=True,
                    action="uncertain",
                )
            )
            continue

        if not is_live:
            unresolved.append(index)
            events.append(
                BomExtractEvent(
                    note_index=index,
                    extractor="regex",
                    resolved=False,
                    degraded=False,
                    action="unparseable",
                )
            )
            continue

        grounded_item: list[BomChangeItem] = []

        def _check_grounded(
            item: BomNoteExtraction,
            source: str = raw_note,
            sink: list[BomChangeItem] = grounded_item,
        ) -> None:
            sink.clear()
            sink.append(_ground_and_normalise(source, item))

        diag = router.complete_structured_with_diagnostics(
            messages=_build_extraction_messages(raw_note),
            response_model=BomNoteExtraction,
            use_fast_model=True,
            validator=_check_grounded,
        )
        if diag.parsed is None or not grounded_item:
            unresolved.append(index)
            overall_degraded = True
            failure_kinds[index] = diag.failure_kind or "other"
            if diag.failure_detail is not None:
                failure_details[index] = diag.failure_detail[:500]
            if diag.raw_output is not None:
                raw_outputs[index] = diag.raw_output[:1000]
            events.append(
                BomExtractEvent(
                    note_index=index,
                    extractor="llm",
                    resolved=False,
                    degraded=True,
                    action="unparseable",
                )
            )
            continue

        resolved_items[index] = grounded_item[0]
        events.append(
            BomExtractEvent(
                note_index=index,
                extractor="llm",
                resolved=True,
                degraded=False,
                action="change",
            )
        )

    ordered_changes = [resolved_items[idx] for idx in sorted(resolved_items)]
    return BomExtractionOutcome(
        changes=ordered_changes,
        unresolved_indices=unresolved,
        degraded=overall_degraded,
        events=events,
        failure_kinds=failure_kinds,
        failure_details=failure_details,
        raw_outputs=raw_outputs,
    )
