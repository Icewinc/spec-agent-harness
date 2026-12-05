"""Dirty BOM note extraction: deterministic regex first, fast LLM fallback.

Follows the three-tier Occam rule:
1. Deterministic regex extraction runs first via :func:`parse_bom_notes`.
2. Only notes that regex cannot resolve are routed one by one to the router's
   fast model (``model_fast``) for Pydantic structured output when running in
   ``openai_compatible`` mode.
3. Missing required fields, schema errors, or ungrounded/fabricated part numbers
   degrade after the configured retry budget so the gate enforces ``FALLBACK``.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from services.rd_gate.domain.bom_rules import (
    BomChangeItem,
    Criticality,
    parse_bom_notes,
)
from services.rd_gate.llm.router import OPENAI_MODE, ModelRouter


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


class BomExtractEvent(BaseModel):
    """Audit payload persisted for each note processed in ``PARSE_INPUT``."""

    stage: Literal["bom_extract"] = "bom_extract"
    note_index: int
    extractor: Literal["regex", "llm"]
    resolved: bool
    degraded: bool


class BomExtractionOutcome(BaseModel):
    """Combined regex + LLM extraction result for a list of BOM notes."""

    changes: list[BomChangeItem] = Field(default_factory=list)
    unresolved_indices: list[int] = Field(default_factory=list)
    degraded: bool = False
    events: list[BomExtractEvent] = Field(default_factory=list)


def _validate_grounded(note: str, extracted: BomNoteExtraction) -> None:
    refdes = extracted.refdes.strip()
    old_part = extracted.old_part_number.strip()
    new_part = extracted.new_part_number.strip()
    if not refdes or not old_part or not new_part:
        raise ValueError(
            "refdes, old_part_number and new_part_number must be non-blank"
        )
    if old_part.lower() == new_part.lower():
        raise ValueError("old_part_number and new_part_number must differ")

    note_lower = note.lower()
    if refdes.lower() not in note_lower:
        raise ValueError("extracted refdes does not appear in source note")
    if old_part.lower() not in note_lower:
        raise ValueError("extracted old_part_number does not appear in source note")
    if new_part.lower() not in note_lower:
        raise ValueError("extracted new_part_number does not appear in source note")

    for alt in extracted.alternates:
        cleaned_alt = alt.strip()
        if not cleaned_alt or cleaned_alt.lower() not in note_lower:
            raise ValueError("extracted alternate does not appear in source note")

    if (
        extracted.old_voltage_rating_v is not None
        and extracted.old_voltage_rating_v <= 0
    ):
        raise ValueError("old_voltage_rating_v must be positive")
    if (
        extracted.new_voltage_rating_v is not None
        and extracted.new_voltage_rating_v <= 0
    ):
        raise ValueError("new_voltage_rating_v must be positive")
    if extracted.old_tolerance_pct is not None and extracted.old_tolerance_pct < 0:
        raise ValueError("old_tolerance_pct must be non-negative")
    if extracted.new_tolerance_pct is not None and extracted.new_tolerance_pct < 0:
        raise ValueError("new_tolerance_pct must be non-negative")


def _build_extraction_messages(note: str) -> list[dict[str, str]]:
    system_prompt = (
        "Extract a single BOM component substitution from the engineering note as "
        "one JSON object with keys: refdes, old_part_number, new_part_number, "
        "criticality ('standard'|'key'|'safety'), alternates (list of strings), "
        "old_voltage_rating_v (number or null), new_voltage_rating_v (number or "
        "null), old_tolerance_pct (number or null), new_tolerance_pct (number or "
        "null). Use ONLY values explicitly present in the text. Never invent "
        "part numbers or refdes; if required fields are missing in the note, "
        "return {}."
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

    Runs deterministic regex parsing first. Only notes that regex cannot parse
    are sent to ``model_fast`` when ``router.settings.mode`` is
    ``openai_compatible``.
    """
    if not notes:
        return BomExtractionOutcome()

    string_notes = [note if isinstance(note, str) else "" for note in notes]
    regex_result = parse_bom_notes(string_notes)

    resolved_items: dict[int, BomChangeItem] = dict(regex_result.resolved_by_index)
    unresolved: list[int] = []
    events: list[BomExtractEvent] = []
    overall_degraded = False

    is_live = router.settings.mode == OPENAI_MODE

    for index, raw_note in enumerate(notes):
        if isinstance(raw_note, str) and index in resolved_items:
            events.append(
                BomExtractEvent(
                    note_index=index,
                    extractor="regex",
                    resolved=True,
                    degraded=False,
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
                )
            )
            continue

        if not isinstance(raw_note, str) or not raw_note.strip():
            unresolved.append(index)
            overall_degraded = True
            events.append(
                BomExtractEvent(
                    note_index=index,
                    extractor="llm",
                    resolved=False,
                    degraded=True,
                )
            )
            continue

        def _check_grounded(item: BomNoteExtraction, source: str = raw_note) -> None:
            _validate_grounded(source, item)

        extracted = router.complete_structured(
            messages=_build_extraction_messages(raw_note),
            response_model=BomNoteExtraction,
            use_fast_model=True,
            validator=_check_grounded,
        )
        if extracted is None:
            unresolved.append(index)
            overall_degraded = True
            events.append(
                BomExtractEvent(
                    note_index=index,
                    extractor="llm",
                    resolved=False,
                    degraded=True,
                )
            )
            continue

        resolved_items[index] = BomChangeItem(
            refdes=extracted.refdes.strip(),
            criticality=extracted.criticality,
            old_part_number=extracted.old_part_number.strip(),
            new_part_number=extracted.new_part_number.strip(),
            alternates=[alt.strip() for alt in extracted.alternates if alt.strip()],
            old_voltage_rating_v=extracted.old_voltage_rating_v,
            new_voltage_rating_v=extracted.new_voltage_rating_v,
            old_tolerance_pct=extracted.old_tolerance_pct,
            new_tolerance_pct=extracted.new_tolerance_pct,
        )
        events.append(
            BomExtractEvent(
                note_index=index,
                extractor="llm",
                resolved=True,
                degraded=False,
            )
        )

    ordered_changes = [resolved_items[idx] for idx in sorted(resolved_items)]
    return BomExtractionOutcome(
        changes=ordered_changes,
        unresolved_indices=unresolved,
        degraded=overall_degraded,
        events=events,
    )
