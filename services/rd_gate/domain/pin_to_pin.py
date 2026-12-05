"""Deterministic cross-brand Pin-to-Pin substitution compliance.

A versioned component parameter library is passed in as plain data; this module
never reads files or the environment. Substitutions are judged purely on
package, pin count, voltage, temperature, current, RoHS and safety flags, so a
degraded replacement becomes a hard rule hit before any model is involved.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, Field, model_validator

from services.rd_gate.domain.bom_rules import (
    BomChangeItem,
    Criticality,
    parse_bom_notes,
)
from services.rd_gate.domain.dvt_rules import RuleHit, Severity


def _normalise_part_number(part_number: str) -> str:
    return part_number.strip().upper()


class ComponentSpec(BaseModel):
    """Structured parameters for one part number in the Pin-to-Pin library."""

    part_number: str = Field(min_length=1)
    manufacturer: str = Field(min_length=1)
    package: str = Field(min_length=1)
    pin_count: int = Field(gt=0)
    voltage_max_v: float = Field(gt=0)
    current_max_a: float = Field(gt=0)
    temp_min_c: float
    temp_max_c: float
    rohs: bool
    safety: bool

    @model_validator(mode="after")
    def _check_numeric_values(self) -> ComponentSpec:
        numeric_fields = (
            ("voltage_max_v", self.voltage_max_v),
            ("current_max_a", self.current_max_a),
            ("temp_min_c", self.temp_min_c),
            ("temp_max_c", self.temp_max_c),
        )
        for name, value in numeric_fields:
            if not math.isfinite(value):
                raise ValueError(f"{name} must be finite")
        if self.temp_min_c >= self.temp_max_c:
            raise ValueError("temp_min_c must be below temp_max_c")
        return self


class PinToPinLibrary(BaseModel):
    """Versioned part parameter library; keys are normalised part numbers."""

    source: str = Field(min_length=1)
    rev: str = Field(min_length=1)
    parts: dict[str, ComponentSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_part_keys(self) -> PinToPinLibrary:
        for key, spec in self.parts.items():
            if _normalise_part_number(key) != key:
                raise ValueError(
                    f"part key {key!r} must be normalised (uppercase, no "
                    "surrounding whitespace)"
                )
            if spec.part_number != key:
                raise ValueError(
                    f"part key {key!r} does not match ComponentSpec.part_number "
                    f"{spec.part_number!r}"
                )
        return self

    def lookup(self, part_number: str) -> ComponentSpec | None:
        """Return the spec for an exact normalised part number, else ``None``."""
        return self.parts.get(_normalise_part_number(part_number))


def _hit(rule: str, severity: Severity, message: str) -> RuleHit:
    return RuleHit(rule_id=f"pin_to_pin.{rule}", severity=severity, message=message)


def _unknown_part_hits(
    old: ComponentSpec | None,
    new: ComponentSpec | None,
    criticality: Criticality,
) -> list[RuleHit]:
    missing: list[str] = []
    if old is None:
        missing.append("old")
    if new is None:
        missing.append("new")
    missing_text = " and ".join(missing)
    if criticality == "safety":
        return [
            _hit(
                "unknown_safety_part",
                "hard",
                f"Pin-to-pin data is unavailable for the {missing_text} part "
                "of a safety-critical substitution; manual safety review is "
                "required",
            )
        ]
    return [
        _hit(
            "unknown_part",
            "warn",
            f"Pin-to-pin data is unavailable for the {missing_text} part; "
            "manual review is required",
        )
    ]


def evaluate_pin_to_pin(
    old: ComponentSpec | None,
    new: ComponentSpec | None,
    *,
    criticality: Criticality,
) -> list[RuleHit]:
    """Judge one substitution; missing library data fails closed by criticality."""
    if old is None or new is None:
        return _unknown_part_hits(old, new, criticality)

    hits: list[RuleHit] = []

    if new.package != old.package:
        hits.append(
            _hit(
                "package_incompatible",
                "hard",
                f"Replacement {new.part_number} package {new.package!r} does "
                f"not match {old.part_number} package {old.package!r}",
            )
        )
    if new.pin_count != old.pin_count:
        hits.append(
            _hit(
                "pin_count_mismatch",
                "hard",
                f"Replacement {new.part_number} has {new.pin_count} pins, "
                f"while {old.part_number} has {old.pin_count}",
            )
        )
    if new.voltage_max_v < old.voltage_max_v:
        hits.append(
            _hit(
                "voltage_below",
                "hard",
                f"Replacement {new.part_number} voltage rating "
                f"{new.voltage_max_v:g} V is below {old.part_number} "
                f"rating {old.voltage_max_v:g} V",
            )
        )
    if new.temp_min_c > old.temp_min_c or new.temp_max_c < old.temp_max_c:
        hits.append(
            _hit(
                "temp_range_narrower",
                "hard",
                f"Replacement {new.part_number} temperature range "
                f"{new.temp_min_c:g}..{new.temp_max_c:g} C does not cover "
                f"{old.part_number} range {old.temp_min_c:g}.."
                f"{old.temp_max_c:g} C",
            )
        )
    if new.current_max_a < old.current_max_a:
        hits.append(
            _hit(
                "current_below",
                "hard",
                f"Replacement {new.part_number} current rating "
                f"{new.current_max_a:g} A is below {old.part_number} "
                f"rating {old.current_max_a:g} A",
            )
        )
    if old.rohs and not new.rohs:
        hits.append(
            _hit(
                "rohs_lost",
                "hard",
                f"Replacement {new.part_number} lost the RoHS compliance "
                f"declared by {old.part_number}",
            )
        )
    if (old.safety or criticality == "safety") and not new.safety:
        if old.safety:
            message = (
                f"Replacement {new.part_number} lost the safety qualification "
                f"declared by {old.part_number}"
            )
        else:
            message = (
                f"Replacement {new.part_number} is not safety-qualified for a "
                f"safety-critical substitution of {old.part_number}"
            )
        hits.append(_hit("safety_lost", "hard", message))
    return hits


def check_pin_to_pin_changes(
    changes: list[BomChangeItem],
    library: PinToPinLibrary,
) -> list[RuleHit]:
    """Check BOM substitutions, preserving change order and sorting by rule."""
    hits: list[RuleHit] = []
    for change in changes:
        old = library.lookup(change.old_part_number)
        new = library.lookup(change.new_part_number)
        change_hits = evaluate_pin_to_pin(
            old,
            new,
            criticality=change.criticality,
        )
        hits.extend(sorted(change_hits, key=lambda hit: hit.rule_id))
    return hits


def _change_key(change: BomChangeItem) -> tuple[str, str, str]:
    return (
        change.refdes.strip().upper(),
        change.old_part_number.strip().upper(),
        change.new_part_number.strip().upper(),
    )


def collect_bom_changes(input_payload: Mapping[str, Any]) -> list[BomChangeItem]:
    """Assemble the substitutions already resolved from a job payload.

    Both the online executor and the offline evaluation call this before
    :func:`check_pin_to_pin_changes`, so structured ``bom_diff`` items and
    deterministically parsed ``bom_notes`` feed the same compliance path. A
    substitution present in both sources is checked once; the first occurrence
    in ``bom_diff`` order wins so the structured payload stays authoritative.
    """
    changes: list[BomChangeItem] = []
    seen: set[tuple[str, str, str]] = set()

    def _append(change: BomChangeItem) -> None:
        key = _change_key(change)
        if key in seen:
            return
        seen.add(key)
        changes.append(change)

    bom_diff = input_payload.get("bom_diff")
    if isinstance(bom_diff, list):
        for item in bom_diff:
            _append(BomChangeItem.model_validate(item))
    bom_notes = input_payload.get("bom_notes")
    if isinstance(bom_notes, list):
        string_notes = [note for note in bom_notes if isinstance(note, str)]
        for change in parse_bom_notes(string_notes).changes:
            _append(change)
    return changes
