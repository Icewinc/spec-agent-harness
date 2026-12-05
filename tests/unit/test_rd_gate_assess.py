"""Shared input-assessment checks.

``assess_inputs`` is the single place that turns a raw job payload into rule
hits and a parse verdict. Both the online executor and the offline evaluation
call it, so the two cannot drift apart.
"""

from __future__ import annotations

import json
from pathlib import Path

from services.rd_gate.domain.assess import Assessment, assess_inputs
from services.rd_gate.domain.dvt_rules import DvtLimits
from services.rd_gate.seeds.dvt import load_dvt_limits

SEED_LIMITS = (
    Path(__file__).resolve().parents[2]
    / "services"
    / "rd_gate"
    / "seeds"
    / "dvt_limits.json"
)

_GURU_LOG = (
    "Guru Meditation Error: Core 0 panic'ed (StoreProhibited). "
    "Exception was unhandled.\n"
    "Core 0 register dump:\n"
    "PC      : 0x400e14ed  EXCCAUSE: 0x0000001d\n"
    "EXCVADDR: 0x00000000\n\n"
    "Backtrace: 0x400e14ed:0x3ffb5030\n"
)


def _limits() -> DvtLimits:
    return DvtLimits.model_validate(json.loads(SEED_LIMITS.read_text(encoding="utf-8")))


def test_load_dvt_limits_reads_the_seed() -> None:
    limits = load_dvt_limits()

    assert "dead_time_ns" in limits.limits
    assert len(limits.limits) == 10


def test_assess_esp32_returns_parse_verdict_without_rule_hits() -> None:
    result = assess_inputs(
        "esp32_panic",
        {"raw_log": _GURU_LOG, "chip_rev": "v3.0"},
        _limits(),
    )

    assert isinstance(result, Assessment)
    assert result.rule_hits == []
    assert result.parse_incomplete is False
    assert result.panic_report is not None
    assert result.panic_report.guru_reason == "StoreProhibited"


def test_assess_esp32_flags_incomplete_parse() -> None:
    result = assess_inputs(
        "esp32_panic",
        {"raw_log": "no panic here", "chip_rev": "v3.0"},
        _limits(),
    )

    assert result.parse_incomplete is True


def test_assess_dvt_returns_hard_hits() -> None:
    measurements = {
        "pwm_freq_khz": 100.0,
        "dead_time_ns": 90.0,
        "adc_vout_offset_mv": 3.2,
        "output_ripple_mvpp": 62.0,
        "full_load_efficiency_pct": 93.2,
        "load_regulation_pct": 0.35,
        "transient_overshoot_pct": 2.4,
        "ocp_trip_pct": 120.0,
        "mosfet_temp_rise_c": 37.5,
        "hipot_leakage_ma": 0.28,
    }

    result = assess_inputs(
        "smps_dvt_release",
        {"measurements": measurements, "spec_rev": "x"},
        _limits(),
    )

    assert any(hit.severity == "hard" for hit in result.rule_hits)
    assert result.panic_report is None


def test_assess_dvt_includes_bom_changes() -> None:
    measurements = {
        "pwm_freq_khz": 100.0,
        "dead_time_ns": 150.0,
        "adc_vout_offset_mv": 3.2,
        "output_ripple_mvpp": 62.0,
        "full_load_efficiency_pct": 93.2,
        "load_regulation_pct": 0.35,
        "transient_overshoot_pct": 2.4,
        "ocp_trip_pct": 120.0,
        "mosfet_temp_rise_c": 37.5,
        "hipot_leakage_ma": 0.28,
    }
    payload = {
        "measurements": measurements,
        "spec_rev": "x",
        "bom_diff": [
            {
                "refdes": "F1",
                "criticality": "safety",
                "old_part_number": "FUSE-5A",
                "new_part_number": "FUSE-3A",
                "alternates": [],
            }
        ],
    }

    result = assess_inputs("smps_dvt_release", payload, _limits())

    assert any(hit.rule_id == "bom.safety_part_changed" for hit in result.rule_hits)
