"""Deterministic DVT hard rules for switching power supply release gating.

Thresholds arrive as a :class:`DvtLimits` value object loaded by the caller, so
this module stays zero-IO. All comparisons are pure Python; no model decides a
numeric verdict.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

Severity = Literal["hard", "warn"]


class RuleHit(BaseModel):
    """A single deterministic rule hit."""

    rule_id: str = Field(min_length=1)
    severity: Severity
    message: str = Field(min_length=1)


class LimitRule(BaseModel):
    """Thresholds for one DVT parameter."""

    target: float | None = None
    hard_tolerance: float | None = None
    warn_tolerance: float | None = None
    hard_min: float | None = None
    hard_max: float | None = None
    warn_min: float | None = None
    warn_max: float | None = None
    unit: str = ""
    description: str = ""
    safety_critical: bool = False


class DvtLimits(BaseModel):
    """Versioned DVT threshold set for one specification revision."""

    spec_rev: str = Field(min_length=1)
    source: str = ""
    product: dict[str, object] = Field(default_factory=dict)
    limits: dict[str, LimitRule]

    @model_validator(mode="after")
    def _check_rules(self) -> DvtLimits:
        if not self.limits:
            raise ValueError("DvtLimits must define at least one parameter")
        for name, rule in self.limits.items():
            if rule.target is None and rule.hard_min is None and rule.hard_max is None:
                raise ValueError(f"'{name}' must define a threshold")
        return self


def _hit(name: str, severity: Severity, message: str) -> RuleHit:
    return RuleHit(rule_id=f"dvt.{name}", severity=severity, message=message)


def _evaluate_tolerance(name: str, value: float, rule: LimitRule) -> list[RuleHit]:
    """Judge a value against a target plus symmetric tolerances."""
    if rule.target is None or rule.hard_tolerance is None:
        return []
    deviation = abs(value - rule.target)
    if deviation > rule.hard_tolerance:
        return [
            _hit(
                name,
                "hard",
                f"{name}={value}{rule.unit} deviates {deviation:.3f} from "
                f"target {rule.target}{rule.unit}, exceeding hard tolerance "
                f"{rule.hard_tolerance}{rule.unit}",
            )
        ]
    if rule.warn_tolerance is not None and deviation > rule.warn_tolerance:
        return [
            _hit(
                name,
                "warn",
                f"{name}={value}{rule.unit} deviates {deviation:.3f} from "
                f"target {rule.target}{rule.unit}, beyond warn tolerance "
                f"{rule.warn_tolerance}{rule.unit}",
            )
        ]
    return []


def _evaluate_range(name: str, value: float, rule: LimitRule) -> list[RuleHit]:
    """Judge a value against minimum/maximum bounds."""
    if rule.hard_min is not None and value < rule.hard_min:
        return [
            _hit(
                name,
                "hard",
                f"{name}={value}{rule.unit} is below hard minimum "
                f"{rule.hard_min}{rule.unit}",
            )
        ]
    if rule.hard_max is not None and value > rule.hard_max:
        return [
            _hit(
                name,
                "hard",
                f"{name}={value}{rule.unit} exceeds hard maximum "
                f"{rule.hard_max}{rule.unit}",
            )
        ]
    if rule.warn_min is not None and value < rule.warn_min:
        return [
            _hit(
                name,
                "warn",
                f"{name}={value}{rule.unit} is below warn minimum "
                f"{rule.warn_min}{rule.unit}",
            )
        ]
    if rule.warn_max is not None and value > rule.warn_max:
        return [
            _hit(
                name,
                "warn",
                f"{name}={value}{rule.unit} exceeds warn maximum "
                f"{rule.warn_max}{rule.unit}",
            )
        ]
    return []


def evaluate_dvt(measurements: dict[str, float], limits: DvtLimits) -> list[RuleHit]:
    """Evaluate DVT measurements against the versioned thresholds.

    A parameter with no measurement is a hard hit: a missing reading cannot
    demonstrate compliance, and silently skipping it would let an incomplete
    report pass the gate.
    """
    hits: list[RuleHit] = []
    for name, rule in limits.limits.items():
        if name not in measurements:
            hits.append(
                _hit(name, "hard", f"{name} measurement is missing from the report")
            )
            continue

        raw = measurements[name]
        if isinstance(raw, bool) or not isinstance(raw, int | float):
            hits.append(_hit(name, "hard", f"{name} measurement is not numeric"))
            continue

        value = float(raw)
        # An offset limit is a magnitude: a negative offset must be judged on
        # its absolute value rather than tripping a minimum bound.
        if name.endswith("_offset_mv"):
            value = abs(value)

        if rule.target is not None and rule.hard_tolerance is not None:
            hits.extend(_evaluate_tolerance(name, value, rule))
        else:
            hits.extend(_evaluate_range(name, value, rule))
    return hits
