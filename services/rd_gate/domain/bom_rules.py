"""Dirty-BOM normalisation and electrical tolerance hard rules.

Real NPI BOMs arrive as inconsistent CSV exports or free-text remarks. This
module extracts the fields that matter for release gating with deterministic
regular expressions — no model is involved — and judges part substitutions
against criticality and electrical tolerance.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, Field

from services.rd_gate.domain.dvt_rules import RuleHit

Criticality = Literal["standard", "key", "safety"]

_REFDES_RE = re.compile(r"^\s*([A-Z]{1,3}\d{1,4})\b")
_NOTE_REFDES_RE = re.compile(r"(?<![A-Za-z0-9-])([A-Z]{1,3}\d{1,4})(?![A-Za-z0-9-])")
# A manufacturer part number always carries at least one digit; a bare word such
# as "MOSFET" is a description, not a part number.
_PART_RE = re.compile(r"\b(?=[A-Z0-9._/-]*\d)([A-Z0-9][A-Z0-9._/-]{5,})\b")
_CANDIDATE_PART_RE = re.compile(
    r"(?<![A-Za-z0-9._/-])"
    r"(?=[A-Za-z0-9._/-]*[A-Z])"
    r"(?=[A-Za-z0-9._/-]*\d)"
    r"(?=[A-Za-z0-9._/-]{6,})"
    r"([A-Z0-9](?:[A-Z0-9._/]|-(?!>))*[A-Z0-9])"
    r"(?![A-Za-z0-9._/-])"
)
_VOLTAGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*V\b", re.IGNORECASE)
_NOTE_VOLTAGE_RE = re.compile(
    r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*V(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_PACKAGE_RE = re.compile(
    r"\b(TO-\d{2,3}|SOT-\d{2,3}|SOIC-\d{1,2}|QFN-?\d{1,2}|TQFP-?\d{2}|BGA-?\d{2,3}|"
    r"\d{4})\b"
)
_CRITICALITY_RE = re.compile(r"\b(safety|key|standard)\b", re.IGNORECASE)
_TOLERANCE_RE = re.compile(r"±\s*(\d+(?:\.\d+)?)\s*%")
_NOTE_TOLERANCE_RE = re.compile(r"(?:±|\+/-)\s*(\d+(?:\.\d+)?)\s*%")
_CHANGE_INTENT_RE = re.compile(
    r"换成|替换为|替代为|替换|替代|改为|改成|变更为|"
    r"\breplaced?\s+(?:by|with)\b|\breplace\b|->|→|=>",
    re.IGNORECASE,
)

_CRITICALITY_ALIASES: dict[str, Criticality] = {
    "安规件": "safety",
    "安规": "safety",
    "关键件": "key",
    "关键": "key",
    "普通件": "standard",
    "普通": "standard",
}


class BomChangeItem(BaseModel):
    """A single part substitution in a BOM diff."""

    refdes: str = Field(min_length=1)
    criticality: Criticality = "standard"
    old_part_number: str = Field(min_length=1)
    new_part_number: str = Field(min_length=1)
    alternates: list[str] = Field(default_factory=list)
    old_voltage_rating_v: float | None = None
    new_voltage_rating_v: float | None = None
    old_tolerance_pct: float | None = None
    new_tolerance_pct: float | None = None


class BomNoteParseResult(BaseModel):
    """Deterministic parse outcome for free-text BOM remarks."""

    changes: list[BomChangeItem] = Field(default_factory=list)
    unresolved_indices: list[int] = Field(default_factory=list)
    resolved_by_index: dict[int, BomChangeItem] = Field(default_factory=dict)


def _normalise_criticality(token: str) -> Criticality | None:
    lowered = token.lower()
    if lowered == "safety":
        return "safety"
    if lowered == "key":
        return "key"
    if lowered == "standard":
        return "standard"
    alias = _CRITICALITY_ALIASES.get(token)
    return alias if alias in {"safety", "key", "standard"} else None


def _mask_spans(text: str, spans: Sequence[tuple[int, int]]) -> str:
    chars = list(text)
    for start, end in spans:
        for idx in range(start, end):
            chars[idx] = " "
    return "".join(chars)


def _candidate_part_matches(text: str) -> list[tuple[int, int, str]]:
    package_spans = [(m.start(), m.end()) for m in _PACKAGE_RE.finditer(text)]
    matches: list[tuple[int, int, str]] = []
    for match in _CANDIDATE_PART_RE.finditer(text):
        token = match.group(1)
        if _PACKAGE_RE.fullmatch(token):
            continue
        if any(
            match.start() >= p_start and match.end() <= p_end
            for p_start, p_end in package_spans
        ):
            continue
        matches.append((match.start(1), match.end(1), token))
    return matches


def extract_candidate_part_numbers(text: str) -> list[str]:
    """Extract candidate manufacturer part numbers in order of appearance."""
    return [token for _, _, token in _candidate_part_matches(text)]


def has_change_intent(text: str) -> bool:
    """Return True when the note expresses a part substitution or change."""
    return bool(_CHANGE_INTENT_RE.search(text))


def _extract_note_criticality(masked_text: str) -> Criticality | None:
    found: set[Criticality] = set()
    for match in _CRITICALITY_RE.finditer(masked_text):
        normalised = _normalise_criticality(match.group(1))
        if normalised is not None:
            found.add(normalised)
    for alias, level in _CRITICALITY_ALIASES.items():
        if alias in masked_text:
            found.add(level)
    if len(found) == 1:
        return next(iter(found))
    return None


def parse_bom_note(note: str) -> BomChangeItem | None:
    """Deterministically parse a single BOM remark into a ``BomChangeItem``.

    Produces a change item if and only if a unique ``refdes``, change intent,
    and two distinct part numbers (old first, new second) can be extracted
    without guessing. Optional voltage/tolerance pairs are attached only when
    exactly two values appear outside part numbers; otherwise they stay ``None``.
    """
    if not note.strip() or not has_change_intent(note):
        return None

    part_matches = _candidate_part_matches(note)
    part_numbers = [token for _, _, token in part_matches]
    if len(part_numbers) != 2 or part_numbers[0] == part_numbers[1]:
        return None

    part_spans = [(start, end) for start, end, _ in part_matches]
    package_spans = [(m.start(), m.end()) for m in _PACKAGE_RE.finditer(note)]
    masked = _mask_spans(note, [*part_spans, *package_spans])

    refdes_matches = list(
        dict.fromkeys(m.group(1) for m in _NOTE_REFDES_RE.finditer(masked))
    )
    if len(refdes_matches) != 1:
        return None

    voltages = [float(m.group(1)) for m in _NOTE_VOLTAGE_RE.finditer(masked)]
    old_voltage: float | None = None
    new_voltage: float | None = None
    if len(voltages) == 2:
        old_voltage, new_voltage = voltages

    tolerances = [float(m.group(1)) for m in _NOTE_TOLERANCE_RE.finditer(masked)]
    old_tolerance: float | None = None
    new_tolerance: float | None = None
    if len(tolerances) == 2:
        old_tolerance, new_tolerance = tolerances

    criticality = _extract_note_criticality(masked) or "standard"

    return BomChangeItem(
        refdes=refdes_matches[0],
        criticality=criticality,
        old_part_number=part_numbers[0],
        new_part_number=part_numbers[1],
        old_voltage_rating_v=old_voltage,
        new_voltage_rating_v=new_voltage,
        old_tolerance_pct=old_tolerance,
        new_tolerance_pct=new_tolerance,
    )


def parse_bom_notes(notes: Sequence[str]) -> BomNoteParseResult:
    """Parse free-text BOM notes, separating resolved changes from unresolved ones."""
    changes: list[BomChangeItem] = []
    unresolved_indices: list[int] = []
    resolved_by_index: dict[int, BomChangeItem] = {}

    for index, note in enumerate(notes):
        parsed = parse_bom_note(note) if isinstance(note, str) else None
        if parsed is None:
            unresolved_indices.append(index)
        else:
            changes.append(parsed)
            resolved_by_index[index] = parsed

    return BomNoteParseResult(
        changes=changes,
        unresolved_indices=unresolved_indices,
        resolved_by_index=resolved_by_index,
    )


def extract_bom_fields(text: str) -> dict[str, object]:
    """Extract release-relevant BOM fields from a dirty CSV row or remark.

    Only fields that can be read deterministically are returned; anything the
    patterns cannot resolve is left absent rather than guessed.
    """
    fields: dict[str, object] = {}

    refdes = _REFDES_RE.match(text)
    if refdes:
        fields["refdes"] = refdes.group(1)

    voltage = _VOLTAGE_RE.search(text)
    if voltage:
        fields["voltage_rating_v"] = float(voltage.group(1))

    package = _PACKAGE_RE.search(text)
    if package:
        fields["package"] = package.group(1)

    tolerance = _TOLERANCE_RE.search(text)
    if tolerance:
        fields["tolerance_pct"] = float(tolerance.group(1))

    for token in re.findall(r"[一-鿿]{2,4}|\b[a-zA-Z]+\b", text):
        criticality = _normalise_criticality(token)
        if criticality is not None:
            fields["criticality"] = criticality
            break

    part = _PART_RE.search(text)
    if part and part.group(1) != fields.get("refdes"):
        fields["part_number"] = part.group(1)

    return fields


def _hit(rule_id: str, severity: Literal["hard", "warn"], message: str) -> RuleHit:
    return RuleHit(rule_id=rule_id, severity=severity, message=message)


def evaluate_bom_changes(changes: list[BomChangeItem]) -> list[RuleHit]:
    """Judge BOM substitutions against criticality and electrical tolerance."""
    hits: list[RuleHit] = []

    for change in changes:
        if change.criticality == "safety":
            hits.append(
                _hit(
                    "bom.safety_part_changed",
                    "hard",
                    f"{change.refdes} is a safety-critical part and its part "
                    f"number changed from {change.old_part_number} to "
                    f"{change.new_part_number}",
                )
            )
            continue

        if (
            change.old_voltage_rating_v is not None
            and change.new_voltage_rating_v is not None
            and change.new_voltage_rating_v < change.old_voltage_rating_v
        ):
            hits.append(
                _hit(
                    "bom.voltage_rating_downgraded",
                    "hard",
                    f"{change.refdes} replacement {change.new_part_number} is "
                    f"rated {change.new_voltage_rating_v} V, below the original "
                    f"{change.old_voltage_rating_v} V",
                )
            )
            continue

        if (
            change.old_tolerance_pct is not None
            and change.new_tolerance_pct is not None
            and change.new_tolerance_pct > change.old_tolerance_pct
        ):
            hits.append(
                _hit(
                    "bom.tolerance_loosened",
                    "hard",
                    f"{change.refdes} replacement tolerance widened from "
                    f"±{change.old_tolerance_pct}% to ±{change.new_tolerance_pct}%",
                )
            )
            continue

        if (
            change.criticality == "key"
            and change.new_part_number not in change.alternates
        ):
            hits.append(
                _hit(
                    "bom.key_part_outside_alternates",
                    "warn",
                    f"{change.refdes} is a key part and {change.new_part_number} "
                    f"is not in the approved alternates list",
                )
            )

    return hits
