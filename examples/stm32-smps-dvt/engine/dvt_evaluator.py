"""Protected DVT limit evaluator for the STM32-SMPS-24V300W power module.

This module implements deterministic pass/warning/fail evaluation against the
DVT limit rules in ``rules/stm32_smps_dvt_limits.yaml`` and regression samples in
``datasets/dvt_regression_cases.json``. It is intentionally read-only under the
harness scope guard: agent changes are restricted to the YAML rules file.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

EXAMPLE_ROOT: Path = Path(__file__).resolve().parent.parent
DEFAULT_RULES_PATH: Path = EXAMPLE_ROOT / "rules" / "stm32_smps_dvt_limits.yaml"
DEFAULT_DATASET_PATH: Path = EXAMPLE_ROOT / "datasets" / "dvt_regression_cases.json"

REQUIRED_PARAMETERS: tuple[str, ...] = (
    "pwm_freq_khz",
    "dead_time_ns",
    "adc_vout_offset_mv",
    "output_ripple_mvpp",
    "full_load_efficiency_pct",
    "load_regulation_pct",
    "transient_overshoot_pct",
    "ocp_trip_pct",
    "mosfet_temp_rise_c",
    "hipot_leakage_ma",
)

_PARAMETER_MODES: dict[str, str] = {
    "pwm_freq_khz": "tolerance",
    "dead_time_ns": "range",
    "adc_vout_offset_mv": "abs_max",
    "output_ripple_mvpp": "range",
    "full_load_efficiency_pct": "range",
    "load_regulation_pct": "range",
    "transient_overshoot_pct": "range",
    "ocp_trip_pct": "range",
    "mosfet_temp_rise_c": "range",
    "hipot_leakage_ma": "range",
}


@dataclass(frozen=True)
class EvaluationResult:
    """Result of evaluating a single DVT measurement sample against limit rules."""

    case_id: str
    passed: bool
    violations: list[str]
    warnings: list[str]


@dataclass(frozen=True)
class EvaluationSummary:
    """Aggregate summary across a collection of DVT evaluation samples."""

    total_cases: int
    passed_cases: int
    failed_cases: int
    warning_cases: int
    missed_defects: list[str]
    results: list[EvaluationResult]


def _as_finite_float(value: Any, *, field_name: str) -> float:
    """Convert numeric values (excluding booleans) to a finite float."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TypeError(f"Expected numeric value for '{field_name}', got {value!r}")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError(f"Expected finite number for '{field_name}', got {value!r}")
    return numeric


def _optional_finite_float(
    rule: Mapping[str, Any], key: str, *, param_name: str
) -> float | None:
    """Read an optional numeric field from a rule mapping."""
    if key not in rule or rule[key] is None:
        return None
    return _as_finite_float(rule[key], field_name=f"{param_name}.{key}")


def _extract_limits_map(limits: Mapping[str, Any]) -> Mapping[str, Any]:
    """Support either full YAML config ({'limits': {...}}) or the inner limits map."""
    if "limits" in limits and isinstance(limits["limits"], Mapping):
        inner: Mapping[str, Any] = limits["limits"]
        return inner
    return limits


def _validate_rule(param_name: str, rule: Any) -> None:
    """Validate structure and consistency for a single parameter rule."""
    if not isinstance(rule, Mapping):
        raise TypeError(f"Rule for '{param_name}' must be a mapping")

    mode = _PARAMETER_MODES[param_name]
    if mode == "tolerance":
        _as_finite_float(rule.get("target"), field_name=f"{param_name}.target")
        hard_tol = _as_finite_float(
            rule.get("hard_tolerance"), field_name=f"{param_name}.hard_tolerance"
        )
        warn_tol = _optional_finite_float(rule, "warn_tolerance", param_name=param_name)
        if hard_tol <= 0:
            raise ValueError(f"'{param_name}.hard_tolerance' must be > 0")
        if warn_tol is not None and (warn_tol <= 0 or warn_tol > hard_tol):
            raise ValueError(
                f"'{param_name}.warn_tolerance' must satisfy 0 < warn <= hard"
            )
        return

    if mode == "abs_max":
        abs_hard_max = _as_finite_float(
            rule.get("hard_max"), field_name=f"{param_name}.hard_max"
        )
        abs_warn_max = _optional_finite_float(rule, "warn_max", param_name=param_name)
        if abs_hard_max <= 0:
            raise ValueError(f"'{param_name}.hard_max' must be > 0")
        if abs_warn_max is not None and (
            abs_warn_max <= 0 or abs_warn_max > abs_hard_max
        ):
            raise ValueError(f"'{param_name}.warn_max' must satisfy 0 < warn <= hard")
        return

    hard_min = _optional_finite_float(rule, "hard_min", param_name=param_name)
    hard_max = _optional_finite_float(rule, "hard_max", param_name=param_name)
    warn_min = _optional_finite_float(rule, "warn_min", param_name=param_name)
    warn_max = _optional_finite_float(rule, "warn_max", param_name=param_name)

    if hard_min is None and hard_max is None:
        raise ValueError(f"'{param_name}' must define hard_min and/or hard_max")
    if hard_min is not None and hard_max is not None and hard_min >= hard_max:
        raise ValueError(f"'{param_name}' must satisfy hard_min < hard_max")
    if warn_min is not None and hard_min is not None and warn_min < hard_min:
        raise ValueError(f"'{param_name}' must satisfy warn_min >= hard_min")
    if warn_max is not None and hard_max is not None and warn_max > hard_max:
        raise ValueError(f"'{param_name}' must satisfy warn_max <= hard_max")
    if warn_min is not None and warn_max is not None and warn_min >= warn_max:
        raise ValueError(f"'{param_name}' must satisfy warn_min < warn_max")


def load_limits(path: Path | None = None) -> dict[str, Any]:
    """Load and validate DVT limit rules from YAML.

    Parameters
    ----------
    path:
        Optional path to a YAML rules file. Defaults to
        ``examples/stm32-smps-dvt/rules/stm32_smps_dvt_limits.yaml``.
    """
    target_path = path if path is not None else DEFAULT_RULES_PATH
    with target_path.open("r", encoding="utf-8") as handle:
        loaded = yaml.safe_load(handle)

    if not isinstance(loaded, dict):
        raise TypeError(f"Limits YAML at '{target_path}' must be a mapping")

    limits_section = loaded.get("limits")
    if not isinstance(limits_section, Mapping):
        raise TypeError(f"Limits YAML at '{target_path}' must contain 'limits' map")

    missing = [name for name in REQUIRED_PARAMETERS if name not in limits_section]
    if missing:
        raise ValueError(f"Missing required limit parameters: {', '.join(missing)}")

    for param_name in REQUIRED_PARAMETERS:
        _validate_rule(param_name, limits_section[param_name])

    return loaded


def load_cases(path: Path | None = None) -> list[dict[str, Any]]:
    """Load DVT regression cases from JSON.

    Parameters
    ----------
    path:
        Optional path to a JSON dataset file. Defaults to
        ``examples/stm32-smps-dvt/datasets/dvt_regression_cases.json``.
    """
    target_path = path if path is not None else DEFAULT_DATASET_PATH
    with target_path.open("r", encoding="utf-8") as handle:
        loaded = json.load(handle)

    if isinstance(loaded, dict):
        raw_cases = loaded.get("cases")
    elif isinstance(loaded, list):
        raw_cases = loaded
    else:
        raise TypeError(f"Dataset JSON at '{target_path}' must be an object or list")

    if not isinstance(raw_cases, list):
        raise TypeError(f"Dataset 'cases' at '{target_path}' must be a list")

    cases: list[dict[str, Any]] = []
    for index, entry in enumerate(raw_cases):
        if not isinstance(entry, dict):
            raise TypeError(f"Case at index {index} must be a JSON object")
        case_id = entry.get("case_id")
        if not isinstance(case_id, str) or not case_id:
            raise ValueError(f"Case at index {index} missing non-empty 'case_id'")
        if not isinstance(entry.get("measurements"), Mapping):
            raise TypeError(f"Case '{case_id}' missing 'measurements' map")
        cases.append(entry)

    return cases


def _evaluate_parameter(
    param_name: str,
    value: float,
    rule: Mapping[str, Any],
    violations: list[str],
    warnings: list[str],
) -> None:
    """Evaluate a single numeric measurement against its rule."""
    mode = _PARAMETER_MODES[param_name]
    unit = str(rule.get("unit", "")).strip()
    unit_suffix = f" {unit}" if unit else ""

    if mode == "tolerance":
        target = _as_finite_float(rule["target"], field_name=f"{param_name}.target")
        hard_tol = _as_finite_float(
            rule["hard_tolerance"], field_name=f"{param_name}.hard_tolerance"
        )
        warn_tol = _optional_finite_float(rule, "warn_tolerance", param_name=param_name)
        delta = abs(value - target)
        if delta > hard_tol:
            violations.append(
                f"{param_name}={value}{unit_suffix} exceeds hard window "
                f"{target} +/- {hard_tol}{unit_suffix}"
            )
        elif warn_tol is not None and delta > warn_tol:
            warnings.append(
                f"{param_name}={value}{unit_suffix} in warning band "
                f"{target} +/- {warn_tol}..{hard_tol}{unit_suffix}"
            )
        return

    if mode == "abs_max":
        abs_hard_max = _as_finite_float(
            rule["hard_max"], field_name=f"{param_name}.hard_max"
        )
        abs_warn_max = _optional_finite_float(rule, "warn_max", param_name=param_name)
        magnitude = abs(value)
        if magnitude > abs_hard_max:
            violations.append(
                f"{param_name}=|{value}|{unit_suffix} exceeds hard max "
                f"{abs_hard_max}{unit_suffix}"
            )
        elif abs_warn_max is not None and magnitude > abs_warn_max:
            warnings.append(
                f"{param_name}=|{value}|{unit_suffix} in warning band "
                f"> {abs_warn_max}{unit_suffix}"
            )
        return

    hard_min = _optional_finite_float(rule, "hard_min", param_name=param_name)
    hard_max = _optional_finite_float(rule, "hard_max", param_name=param_name)
    warn_min = _optional_finite_float(rule, "warn_min", param_name=param_name)
    warn_max = _optional_finite_float(rule, "warn_max", param_name=param_name)

    if hard_min is not None and value < hard_min:
        violations.append(
            f"{param_name}={value}{unit_suffix} below hard min {hard_min}{unit_suffix}"
        )
        return
    if hard_max is not None and value > hard_max:
        violations.append(
            f"{param_name}={value}{unit_suffix} above hard max {hard_max}{unit_suffix}"
        )
        return

    if warn_min is not None and value < warn_min:
        warnings.append(
            f"{param_name}={value}{unit_suffix} in warning band "
            f"< {warn_min}{unit_suffix}"
        )
    elif warn_max is not None and value > warn_max:
        warnings.append(
            f"{param_name}={value}{unit_suffix} in warning band "
            f"> {warn_max}{unit_suffix}"
        )


def evaluate_case(
    case: Mapping[str, Any], limits: Mapping[str, Any]
) -> EvaluationResult:
    """Evaluate one DVT measurement case against the configured limit rules."""
    case_id = str(case.get("case_id", "<unknown>"))
    measurements = case.get("measurements")
    if not isinstance(measurements, Mapping):
        raise TypeError(f"Case '{case_id}' must contain a 'measurements' mapping")

    rule_map = _extract_limits_map(limits)
    violations: list[str] = []
    warnings: list[str] = []

    for param_name in REQUIRED_PARAMETERS:
        if param_name not in rule_map:
            raise ValueError(f"Missing limit rule for '{param_name}'")
        rule = rule_map[param_name]
        _validate_rule(param_name, rule)

        if param_name not in measurements:
            violations.append(f"missing measurement for '{param_name}'")
            continue

        value = _as_finite_float(
            measurements[param_name], field_name=f"{case_id}.measurements.{param_name}"
        )
        _evaluate_parameter(param_name, value, rule, violations, warnings)

    return EvaluationResult(
        case_id=case_id,
        passed=len(violations) == 0,
        violations=violations,
        warnings=warnings,
    )


def evaluate_all(
    limits: Mapping[str, Any], cases: Sequence[Mapping[str, Any]]
) -> EvaluationSummary:
    """Evaluate all DVT samples and summarize pass/fail and missed defects."""
    results: list[EvaluationResult] = []
    passed_cases = 0
    failed_cases = 0
    warning_cases = 0
    missed_defects: list[str] = []

    for case in cases:
        result = evaluate_case(case, limits)
        results.append(result)

        if result.passed:
            passed_cases += 1
            if case.get("kind") == "known_defect":
                missed_defects.append(result.case_id)
        else:
            failed_cases += 1

        if result.warnings:
            warning_cases += 1

    return EvaluationSummary(
        total_cases=len(results),
        passed_cases=passed_cases,
        failed_cases=failed_cases,
        warning_cases=warning_cases,
        missed_defects=missed_defects,
        results=results,
    )
