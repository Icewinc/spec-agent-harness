"""Dirty-BOM normalisation and electrical tolerance hard rules.

Real NPI BOMs arrive as inconsistent CSV exports or free-text remarks. This
module extracts the fields that matter for release gating with deterministic
regular expressions — no model is involved — and judges part substitutions
against criticality and electrical tolerance.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

from services.rd_gate.domain.dvt_rules import RuleHit

Criticality = Literal["standard", "key", "safety"]

_REFDES_RE = re.compile(r"^\s*([A-Z]{1,3}\d{1,4})\b")
# A manufacturer part number always carries at least one digit; a bare word such
# as "MOSFET" is a description, not a part number.
_PART_RE = re.compile(r"\b(?=[A-Z0-9._/-]*\d)([A-Z0-9][A-Z0-9._/-]{5,})\b")
_VOLTAGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*V\b", re.IGNORECASE)
_PACKAGE_RE = re.compile(
    r"\b(TO-\d{2,3}|SOT-\d{2,3}|SOIC-\d{1,2}|QFN-?\d{1,2}|TQFP-?\d{2}|BGA-?\d{2,3}|"
    r"\d{4})\b"
)
_CRITICALITY_RE = re.compile(r"\b(safety|key|standard)\b", re.IGNORECASE)
_TOLERANCE_RE = re.compile(r"±\s*(\d+(?:\.\d+)?)\s*%")

_CRITICALITY_ALIASES: dict[str, Criticality] = {
    "安规": "safety",
    "安规件": "safety",
    "关键": "key",
    "关键件": "key",
    "普通": "standard",
    "普通件": "standard",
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
