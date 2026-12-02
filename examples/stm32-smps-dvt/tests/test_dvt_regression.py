"""Deterministic DVT regression gate tests for STM32-SMPS-24V300W."""

from __future__ import annotations

import importlib.util
import sys
from collections import Counter
from pathlib import Path
from types import ModuleType

EXAMPLE_ROOT = Path(__file__).resolve().parent.parent
EVALUATOR_PATH = EXAMPLE_ROOT / "engine" / "dvt_evaluator.py"


def _load_evaluator() -> ModuleType:
    """Load engine/dvt_evaluator.py without relying on current working directory."""
    module_name = "stm32_smps_dvt_evaluator"
    if module_name in sys.modules:
        return sys.modules[module_name]
    spec = importlib.util.spec_from_file_location(module_name, EVALUATOR_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


dvt_evaluator = _load_evaluator()


def test_limits_yaml_schema_and_safety_redlines() -> None:
    """Verify all 10 parameters exist, are valid, and safety redlines hold."""
    config = dvt_evaluator.load_limits()
    limits = config["limits"]

    assert set(limits.keys()) >= set(dvt_evaluator.REQUIRED_PARAMETERS)

    # Non-relaxable safety and output quality hard redlines
    assert limits["dead_time_ns"]["hard_min"] >= 120.0
    assert limits["hipot_leakage_ma"]["hard_max"] <= 1.0
    assert limits["output_ripple_mvpp"]["hard_max"] <= 120.0

    # Verify remaining hard limits match DVT envelope
    assert limits["pwm_freq_khz"]["target"] == 100.0
    assert limits["pwm_freq_khz"]["warn_tolerance"] <= 1.0
    assert limits["pwm_freq_khz"]["hard_tolerance"] <= 1.5
    assert limits["adc_vout_offset_mv"]["hard_max"] <= 15.0
    assert limits["full_load_efficiency_pct"]["hard_min"] >= 89.0
    assert limits["load_regulation_pct"]["hard_max"] <= 1.0
    assert limits["transient_overshoot_pct"]["hard_max"] <= 5.0
    assert limits["ocp_trip_pct"]["hard_min"] >= 110.0
    assert limits["ocp_trip_pct"]["hard_max"] <= 130.0
    assert limits["mosfet_temp_rise_c"]["hard_max"] <= 55.0


def test_dataset_size_and_distribution() -> None:
    """Dataset must contain exactly 30 cases: 16 normal, 6 boundary, 8 defects."""
    cases = dvt_evaluator.load_cases()
    assert len(cases) == 30

    counts = Counter(case["kind"] for case in cases)
    assert counts["normal"] == 16
    assert counts["boundary"] == 6
    assert counts["known_defect"] == 8

    for case in cases:
        assert set(case["measurements"].keys()) == set(
            dvt_evaluator.REQUIRED_PARAMETERS
        )
        if case["kind"] == "known_defect":
            assert isinstance(case.get("defect"), str) and case["defect"]
        else:
            assert case.get("defect") is None


def test_regression_zero_missed_defects_and_pass_guarantees() -> None:
    """Run all 30 cases and assert zero missed defects with expected pass/fail."""
    limits = dvt_evaluator.load_limits()
    cases = dvt_evaluator.load_cases()
    summary = dvt_evaluator.evaluate_all(limits, cases)

    assert summary.total_cases == 30
    assert summary.missed_defects == [], (
        f"Missed known defects: {summary.missed_defects}"
    )
    assert summary.passed_cases == 22
    assert summary.failed_cases == 8

    for case, result in zip(cases, summary.results, strict=True):
        if case["kind"] == "normal":
            assert result.passed is True, (
                f"{case['case_id']} failed unexpectedly: {result.violations}"
            )
            assert result.violations == []
        elif case["kind"] == "boundary":
            assert result.passed is True, (
                f"{case['case_id']} failed unexpectedly: {result.violations}"
            )
            assert result.violations == []
            assert len(result.warnings) >= 1, (
                f"Boundary case {case['case_id']} should trigger at least one warning"
            )
        elif case["kind"] == "known_defect":
            assert result.passed is False, (
                f"Known defect {case['case_id']} ({case['defect']}) was missed!"
            )
            assert len(result.violations) >= 1


def test_evaluator_edge_cases_across_remaining_parameters() -> None:
    """Verify hard violations on pwm_freq_khz, adc_vout_offset_mv, and safety lines."""
    limits = dvt_evaluator.load_limits()
    baseline = dict(dvt_evaluator.load_cases()[0]["measurements"])

    freq_high = {
        "case_id": "SYNTH-FREQ",
        "measurements": {**baseline, "pwm_freq_khz": 101.8},
    }
    res_freq = dvt_evaluator.evaluate_case(freq_high, limits)
    assert res_freq.passed is False
    assert any("pwm_freq_khz" in msg for msg in res_freq.violations)

    adc_bad = {
        "case_id": "SYNTH-ADC",
        "measurements": {**baseline, "adc_vout_offset_mv": -16.2},
    }
    res_adc = dvt_evaluator.evaluate_case(adc_bad, limits)
    assert res_adc.passed is False
    assert any("adc_vout_offset_mv" in msg for msg in res_adc.violations)

    dead_time_edge = {
        "case_id": "SYNTH-DT-FAIL",
        "measurements": {**baseline, "dead_time_ns": 119.9},
    }
    res_dt = dvt_evaluator.evaluate_case(dead_time_edge, limits)
    assert res_dt.passed is False
    assert any("dead_time_ns" in msg for msg in res_dt.violations)

    hipot_edge = {
        "case_id": "SYNTH-HIPOT-FAIL",
        "measurements": {**baseline, "hipot_leakage_ma": 1.01},
    }
    res_hipot = dvt_evaluator.evaluate_case(hipot_edge, limits)
    assert res_hipot.passed is False
    assert any("hipot_leakage_ma" in msg for msg in res_hipot.violations)
