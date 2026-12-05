"""DVT hard-rule, dirty-BOM and tri-state gate checks for the RD gate platform.

Thresholds are versioned seed data loaded by the caller and passed into the
domain layer as plain structures, so ``domain/`` stays zero-IO. A consistency
test pins every threshold against ``examples/stm32-smps-dvt/`` so the platform
copy cannot drift from the reference rules.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from services.rd_gate.domain.assess import assess_inputs
from services.rd_gate.domain.bom_rules import (
    BomChangeItem,
    classify_bom_note,
    evaluate_bom_changes,
    extract_bom_fields,
    extract_candidate_part_numbers,
    has_change_intent,
    parse_bom_note,
    parse_bom_notes,
    resolve_note_direction,
)
from services.rd_gate.domain.dvt_rules import DvtLimits, RuleHit, evaluate_dvt
from services.rd_gate.domain.gate import (
    Decision,
    GateInput,
    decide,
)

EXAMPLE_RULES = (
    Path(__file__).resolve().parents[2]
    / "examples"
    / "stm32-smps-dvt"
    / "rules"
    / "stm32_smps_dvt_limits.yaml"
)
SEED_LIMITS = (
    Path(__file__).resolve().parents[2]
    / "services"
    / "rd_gate"
    / "seeds"
    / "dvt_limits.json"
)

NOMINAL = {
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


def _limits() -> DvtLimits:
    payload = json.loads(SEED_LIMITS.read_text(encoding="utf-8"))
    return DvtLimits.model_validate(payload)


def test_seed_matches_example_rule_values_exactly() -> None:
    """The platform copy must not drift from the reference rule file."""
    import yaml

    example = yaml.safe_load(EXAMPLE_RULES.read_text(encoding="utf-8"))
    seed = json.loads(SEED_LIMITS.read_text(encoding="utf-8"))

    assert set(seed["limits"]) == set(example["limits"]), (
        "parameter names must match the reference rules exactly"
    )
    for name, reference in example["limits"].items():
        assert seed["limits"][name] == reference, f"{name} threshold drifted"


def test_nominal_measurements_produce_no_hits() -> None:
    hits = evaluate_dvt(NOMINAL, _limits())

    assert hits == []


def test_dead_time_below_hard_minimum_is_a_hard_hit() -> None:
    measurements = {**NOMINAL, "dead_time_ns": 100.0}

    hits = evaluate_dvt(measurements, _limits())

    hard = [hit for hit in hits if hit.severity == "hard"]
    assert hard, "dead time below 120 ns must be a hard red line"
    assert any(hit.rule_id == "dvt.dead_time_ns" for hit in hard)


def test_dead_time_at_hard_minimum_passes() -> None:
    measurements = {**NOMINAL, "dead_time_ns": 120.0}

    hits = evaluate_dvt(measurements, _limits())

    assert not [hit for hit in hits if hit.rule_id == "dvt.dead_time_ns"]


def test_ripple_between_warn_and_hard_is_a_warning() -> None:
    measurements = {**NOMINAL, "output_ripple_mvpp": 100.0}

    hits = evaluate_dvt(measurements, _limits())

    ripple = [hit for hit in hits if hit.rule_id == "dvt.output_ripple_mvpp"]
    assert ripple and ripple[0].severity == "warn"


def test_ripple_above_hard_maximum_is_a_hard_hit() -> None:
    measurements = {**NOMINAL, "output_ripple_mvpp": 130.0}

    hits = evaluate_dvt(measurements, _limits())

    ripple = [hit for hit in hits if hit.rule_id == "dvt.output_ripple_mvpp"]
    assert ripple and ripple[0].severity == "hard"


def test_hipot_leakage_above_hard_maximum_is_a_hard_hit() -> None:
    measurements = {**NOMINAL, "hipot_leakage_ma": 1.5}

    hits = evaluate_dvt(measurements, _limits())

    assert any(
        hit.rule_id == "dvt.hipot_leakage_ma" and hit.severity == "hard" for hit in hits
    )


def test_efficiency_below_hard_minimum_is_a_hard_hit() -> None:
    measurements = {**NOMINAL, "full_load_efficiency_pct": 88.0}

    hits = evaluate_dvt(measurements, _limits())

    assert any(
        hit.rule_id == "dvt.full_load_efficiency_pct" and hit.severity == "hard"
        for hit in hits
    )


def test_pwm_frequency_outside_hard_tolerance_is_a_hard_hit() -> None:
    measurements = {**NOMINAL, "pwm_freq_khz": 103.0}

    hits = evaluate_dvt(measurements, _limits())

    assert any(
        hit.rule_id == "dvt.pwm_freq_khz" and hit.severity == "hard" for hit in hits
    )


def test_adc_offset_uses_absolute_value() -> None:
    """The limit is a magnitude, so a negative offset must be judged the same."""
    positive = evaluate_dvt({**NOMINAL, "adc_vout_offset_mv": 18.0}, _limits())
    negative = evaluate_dvt({**NOMINAL, "adc_vout_offset_mv": -18.0}, _limits())

    assert positive and negative
    assert positive[0].severity == negative[0].severity == "hard"


def test_ocp_trip_outside_window_is_a_hard_hit() -> None:
    measurements = {**NOMINAL, "ocp_trip_pct": 140.0}

    hits = evaluate_dvt(measurements, _limits())

    assert any(
        hit.rule_id == "dvt.ocp_trip_pct" and hit.severity == "hard" for hit in hits
    )


def test_missing_measurement_is_reported_not_silently_ignored() -> None:
    measurements = {
        key: value for key, value in NOMINAL.items() if key != "dead_time_ns"
    }

    hits = evaluate_dvt(measurements, _limits())

    missing = [hit for hit in hits if hit.rule_id == "dvt.dead_time_ns"]
    assert missing, "a missing measurement must not pass silently"
    assert missing[0].severity == "hard"


def test_rule_hit_carries_rule_id_severity_and_message() -> None:
    hits = evaluate_dvt({**NOMINAL, "dead_time_ns": 100.0}, _limits())

    assert hits
    hit = hits[0]
    assert isinstance(hit, RuleHit)
    assert hit.rule_id and hit.message
    assert hit.severity in {"hard", "warn"}


def test_extract_bom_fields_from_dirty_remark_text() -> None:
    dirty = "Q1  MOSFET  IPB017N06N3G  60V  TO-263  key  备注:替代料"

    fields = extract_bom_fields(dirty)

    assert fields["refdes"] == "Q1"
    assert fields["part_number"] == "IPB017N06N3G"
    assert fields["voltage_rating_v"] == 60.0
    assert fields["package"] == "TO-263"
    assert fields["criticality"] == "key"


def test_extract_bom_fields_handles_csv_style_row() -> None:
    row = "C12,GRM188R71H104KA93D,50V,0603,standard"

    fields = extract_bom_fields(row)

    assert fields["refdes"] == "C12"
    assert fields["part_number"] == "GRM188R71H104KA93D"
    assert fields["voltage_rating_v"] == 50.0
    assert fields["criticality"] == "standard"


def test_safety_part_change_is_a_hard_hit() -> None:
    changes = [
        BomChangeItem(
            refdes="F1",
            criticality="safety",
            old_part_number="FUSE-250V-5A",
            new_part_number="FUSE-250V-3A",
            alternates=[],
        )
    ]

    hits = evaluate_bom_changes(changes)

    assert hits and hits[0].severity == "hard"


def test_key_part_change_outside_alternates_is_a_warning() -> None:
    changes = [
        BomChangeItem(
            refdes="Q1",
            criticality="key",
            old_part_number="IPB017N06N3G",
            new_part_number="UNKNOWN-MOSFET",
            alternates=["IPB017N06N3G-ALT"],
        )
    ]

    hits = evaluate_bom_changes(changes)

    assert hits and hits[0].severity == "warn"


def test_key_part_change_inside_alternates_passes() -> None:
    changes = [
        BomChangeItem(
            refdes="Q1",
            criticality="key",
            old_part_number="IPB017N06N3G",
            new_part_number="IPB017N06N3G-ALT",
            alternates=["IPB017N06N3G-ALT"],
        )
    ]

    hits = evaluate_bom_changes(changes)

    assert hits == []


def test_replacement_with_lower_voltage_rating_is_a_hard_hit() -> None:
    changes = [
        BomChangeItem(
            refdes="Q1",
            criticality="standard",
            old_part_number="IPB017N06N3G",
            new_part_number="IPB017N03N3G",
            alternates=[],
            old_voltage_rating_v=60.0,
            new_voltage_rating_v=30.0,
        )
    ]

    hits = evaluate_bom_changes(changes)

    assert hits and hits[0].severity == "hard"


def test_standard_part_change_without_rating_drop_passes() -> None:
    changes = [
        BomChangeItem(
            refdes="R1",
            criticality="standard",
            old_part_number="RC0603-10K",
            new_part_number="RC0603-10K-ALT",
            alternates=[],
        )
    ]

    hits = evaluate_bom_changes(changes)

    assert hits == []


def test_degraded_synthesis_falls_back() -> None:
    """A model answer that failed schema validation must block the gate."""
    from services.rd_gate.domain.gate import GateInput, decide

    decision = decide(
        GateInput(
            rule_hits=[],
            evidence_count=3,
            has_page_anchors=True,
            has_active_document=True,
            parse_incomplete=False,
            release_action=False,
            synthesis_degraded=True,
        )
    )

    assert decision.decision is Decision.FALLBACK
    assert any("schema" in reason.lower() for reason in decision.reasons)


def test_uncontrolled_errata_code_falls_back() -> None:
    """A log naming an errata code the corpus does not hold must be blocked."""
    from services.rd_gate.domain.gate import GateInput, decide

    decision = decide(
        GateInput(
            rule_hits=[],
            evidence_count=3,
            has_page_anchors=True,
            has_active_document=True,
            parse_incomplete=False,
            release_action=False,
            unknown_errata_codes=["CPU-9.99"],
        )
    )

    assert decision.decision is Decision.FALLBACK
    assert any("CPU-9.99" in reason for reason in decision.reasons)


def test_known_errata_code_does_not_fall_back() -> None:
    from services.rd_gate.domain.gate import GateInput, decide

    decision = decide(
        GateInput(
            rule_hits=[],
            evidence_count=3,
            has_page_anchors=True,
            has_active_document=True,
            parse_incomplete=False,
            release_action=False,
            unknown_errata_codes=[],
        )
    )

    assert decision.decision is Decision.PASS


def test_extract_errata_codes_from_log() -> None:
    from services.rd_gate.domain.esp32_panic import extract_errata_codes

    log = "Guru Meditation Error: Core 0 panic'ed (CPU-9.99). Exception was unhandled."

    assert extract_errata_codes(log) == ["CPU-9.99"]


def test_extract_errata_codes_ignores_register_names() -> None:
    from services.rd_gate.domain.esp32_panic import extract_errata_codes

    log = "PC : 0x400e14ed EXCCAUSE: 0x0000001d EXCVADDR: 0x00000000"

    assert extract_errata_codes(log) == []


def test_gate_falls_back_on_hard_hit() -> None:
    decision = decide(
        GateInput(
            rule_hits=[
                RuleHit(rule_id="dvt.dead_time_ns", severity="hard", message="x")
            ],
            evidence_count=3,
            has_page_anchors=True,
            has_active_document=True,
            parse_incomplete=False,
            release_action=False,
        )
    )

    assert decision.decision is Decision.FALLBACK
    assert decision.fast_path is True


def test_gate_falls_back_on_incomplete_parse() -> None:
    decision = decide(
        GateInput(
            rule_hits=[],
            evidence_count=3,
            has_page_anchors=True,
            has_active_document=True,
            parse_incomplete=True,
            release_action=False,
        )
    )

    assert decision.decision is Decision.FALLBACK


def test_gate_falls_back_without_active_document() -> None:
    decision = decide(
        GateInput(
            rule_hits=[],
            evidence_count=3,
            has_page_anchors=True,
            has_active_document=False,
            parse_incomplete=False,
            release_action=False,
        )
    )

    assert decision.decision is Decision.FALLBACK


def test_gate_falls_back_without_page_anchors() -> None:
    decision = decide(
        GateInput(
            rule_hits=[],
            evidence_count=3,
            has_page_anchors=False,
            has_active_document=True,
            parse_incomplete=False,
            release_action=False,
        )
    )

    assert decision.decision is Decision.FALLBACK


def test_gate_needs_review_on_warning() -> None:
    decision = decide(
        GateInput(
            rule_hits=[
                RuleHit(rule_id="dvt.output_ripple_mvpp", severity="warn", message="x")
            ],
            evidence_count=3,
            has_page_anchors=True,
            has_active_document=True,
            parse_incomplete=False,
            release_action=False,
        )
    )

    assert decision.decision is Decision.NEEDS_REVIEW


def test_gate_needs_review_on_thin_evidence() -> None:
    decision = decide(
        GateInput(
            rule_hits=[],
            evidence_count=1,
            has_page_anchors=True,
            has_active_document=True,
            parse_incomplete=False,
            release_action=False,
        )
    )

    assert decision.decision is Decision.NEEDS_REVIEW


def test_gate_needs_review_on_release_action() -> None:
    decision = decide(
        GateInput(
            rule_hits=[],
            evidence_count=3,
            has_page_anchors=True,
            has_active_document=True,
            parse_incomplete=False,
            release_action=True,
        )
    )

    assert decision.decision is Decision.NEEDS_REVIEW


def test_gate_passes_when_everything_is_clean() -> None:
    decision = decide(
        GateInput(
            rule_hits=[],
            evidence_count=3,
            has_page_anchors=True,
            has_active_document=True,
            parse_incomplete=False,
            release_action=False,
        )
    )

    assert decision.decision is Decision.PASS
    assert decision.fast_path is False


def test_gate_decision_records_reasons() -> None:
    decision = decide(
        GateInput(
            rule_hits=[
                RuleHit(rule_id="dvt.dead_time_ns", severity="hard", message="x")
            ],
            evidence_count=3,
            has_page_anchors=True,
            has_active_document=True,
            parse_incomplete=False,
            release_action=False,
        )
    )

    assert decision.reasons, "a blocking decision must explain itself"


def test_gate_is_deterministic() -> None:
    payload = GateInput(
        rule_hits=[],
        evidence_count=1,
        has_page_anchors=True,
        has_active_document=True,
        parse_incomplete=False,
        release_action=False,
    )

    assert decide(payload) == decide(payload)


def test_gate_never_uses_confidence_floats() -> None:
    """The gate must stay deterministic: no subjective confidence field."""
    fields = set(GateInput.model_fields)

    assert not any("confidence" in name.lower() for name in fields)
    assert not any("score" in name.lower() for name in fields)


@pytest.mark.parametrize("severity", ["hard", "warn"])
def test_rule_hit_severity_is_constrained(severity: str) -> None:
    hit = RuleHit(rule_id="x", severity=severity, message="m")

    assert hit.severity == severity


def test_parse_bom_note_extracts_voltage_downgrade_deterministically() -> None:
    note = "Q1 原 IPB017N06N3G 换成 IPB017N03N3G，60V→30V"

    assert extract_candidate_part_numbers(note) == ["IPB017N06N3G", "IPB017N03N3G"]
    assert has_change_intent(note) is True

    item = parse_bom_note(note)

    assert item is not None
    assert item.refdes == "Q1"
    assert item.old_part_number == "IPB017N06N3G"
    assert item.new_part_number == "IPB017N03N3G"
    assert item.old_voltage_rating_v == 60.0
    assert item.new_voltage_rating_v == 30.0
    hits = evaluate_bom_changes([item])
    assert any(
        h.rule_id == "bom.voltage_rating_downgraded" and h.severity == "hard"
        for h in hits
    )


def test_parse_bom_note_extracts_safety_criticality_without_false_voltage() -> None:
    note = "F1 安规件 FUSE-250V-5A 替换为 FUSE-250V-3A"

    item = parse_bom_note(note)

    assert item is not None
    assert item.refdes == "F1"
    assert item.criticality == "safety"
    assert item.old_part_number == "FUSE-250V-5A"
    assert item.new_part_number == "FUSE-250V-3A"
    assert item.old_voltage_rating_v is None
    assert item.new_voltage_rating_v is None
    hits = evaluate_bom_changes([item])
    assert any(
        h.rule_id == "bom.safety_part_changed" and h.severity == "hard" for h in hits
    )


def test_parse_bom_note_extracts_tolerance_and_english_replace() -> None:
    note = "R12 key RC0603FR-0710KL replaced by RC0603JR-0710KL, ±1% -> ±5%"

    item = parse_bom_note(note)

    assert item is not None
    assert item.refdes == "R12"
    assert item.criticality == "key"
    assert item.old_tolerance_pct == 1.0
    assert item.new_tolerance_pct == 5.0
    hits = evaluate_bom_changes([item])
    assert any(
        h.rule_id == "bom.tolerance_loosened" and h.severity == "hard" for h in hits
    )


def test_parse_bom_notes_never_guesses_ambiguous_or_incomplete_notes() -> None:
    notes = [
        "Q1 原 IPB017N06N3G 换成 IPB017N03N3G，60V",  # single voltage -> leave None
        "Q2 replaced by IPB017N03N3G",  # missing old part number -> unresolved
        "C1 GRM188R71H104KA93D GRM188R71E104KA01D",  # no change intent -> unresolved
    ]

    result = parse_bom_notes(notes)

    assert len(result.changes) == 1
    assert result.changes[0].old_voltage_rating_v is None
    assert result.changes[0].new_voltage_rating_v is None
    assert result.unresolved_indices == [1, 2]


def test_assess_inputs_merges_bom_notes_and_flags_unresolved_offline() -> None:
    payload = {
        "measurements": NOMINAL,
        "spec_rev": "Rev A",
        "bom_notes": [
            "Q1 原 IPB017N06N3G 换成 IPB017N03N3G，60V→30V",
            "请确认功率管替代方案",
        ],
    }

    assessment = assess_inputs("smps_dvt_release", payload, _limits())

    assert assessment.parse_incomplete is True
    assert any(
        hit.rule_id == "bom.voltage_rating_downgraded" for hit in assessment.rule_hits
    )
    decision = decide(
        GateInput(
            rule_hits=assessment.rule_hits,
            evidence_count=3,
            has_page_anchors=True,
            has_active_document=True,
            parse_incomplete=assessment.parse_incomplete,
            release_action=True,
        )
    )
    assert decision.decision is Decision.FALLBACK


@pytest.mark.parametrize(
    "note",
    [
        "Q1 原 IPB017N06N3G 不换成 IPB017N03N3G",
        "Q1 原 IPB017N06N3G 无需替换 IPB017N03N3G",
        "Q1 原 IPB017N06N3G 不替换为 IPB017N03N3G",
        "Q1 待确认是否将 IPB017N06N3G 替换为 IPB017N03N3G",
        "如果 Q1 原 IPB017N06N3G 换成 IPB017N03N3G",
        "可能把 Q1 原 IPB017N06N3G 替换为 IPB017N03N3G",
        "若 Q1 原 IPB017N06N3G 改为 IPB017N03N3G",
        "Q1 原 IPB017N06N3G 不换成 IPB017N03N3G，60V→30V",
        "Q1 仍用原料 IPB017N06N3G",
    ],
)
def test_negated_or_uncertain_change_intent_stays_unresolved(note: str) -> None:
    assert parse_bom_note(note) is None
    result = parse_bom_notes([note])
    assert result.changes == []
    assert result.unresolved_indices == [0]


@pytest.mark.parametrize(
    "note",
    [
        "F1 非安规件 FUSE-250V-5A 替换为 FUSE-250V-3A",
        "Q1 不是关键件 IPB017N06N3G 换成 IPB017N03N3G",
        "F1 不属于安规 FUSE-250V-5A 替换为 FUSE-250V-3A",
        "Q1 不是普通件 IPB017N06N3G 换成 IPB017N03N3G",
        "F1 non-safety FUSE-250V-5A replaced by FUSE-250V-3A",
        "F1 安规件 关键件 FUSE-250V-5A 替换为 FUSE-250V-3A",
    ],
)
def test_negated_or_conflicting_criticality_stays_unresolved(note: str) -> None:
    assert parse_bom_note(note) is None
    result = parse_bom_notes([note])
    assert result.changes == []
    assert result.unresolved_indices == [0]


def test_parse_bom_note_handles_instrumental_new_replaces_old_order() -> None:
    note = "Q1 用 30V 新料 D4E5F6 替换 60V 旧料 A1B2C3"

    item = parse_bom_note(note)

    assert item is not None
    assert item.refdes == "Q1"
    assert item.old_part_number == "A1B2C3"
    assert item.new_part_number == "D4E5F6"
    assert item.old_voltage_rating_v == 60.0
    assert item.new_voltage_rating_v == 30.0
    hits = evaluate_bom_changes([item])
    assert any(
        h.rule_id == "bom.voltage_rating_downgraded" and h.severity == "hard"
        for h in hits
    )


def test_parse_bom_note_handles_english_active_replaces_and_rejects_ambiguous() -> None:
    active = parse_bom_note("Q1 D4E5F6 replaces A1B2C3")
    assert active is not None
    assert active.old_part_number == "A1B2C3"
    assert active.new_part_number == "D4E5F6"

    ambiguous = parse_bom_note("Q1 A1B2C3 替换 D4E5F6")
    assert ambiguous is None


@pytest.mark.parametrize(
    ("note", "expected_class"),
    [
        ("Q1 原 IPB017N06N3G 不会替换 IPB017N03N3G", "no_change"),
        ("Q1 原 IPB017N06N3G 不再替换 IPB017N03N3G", "no_change"),
        ("Q1 原 IPB017N06N3G 未曾替换 IPB017N03N3G", "no_change"),
        ("Q1 原 IPB017N06N3G 不需要替换 IPB017N03N3G", "no_change"),
        ("Q1 原 IPB017N06N3G 不打算替换 IPB017N03N3G", "no_change"),
        ("Q1 原 IPB017N06N3G 没换成 IPB017N03N3G", "no_change"),
        ("Q1 原 IPB017N06N3G 无替换 IPB017N03N3G", "no_change"),
        ("Q1 原 IPB017N06N3G 不必替换 IPB017N03N3G", "no_change"),
        ("Q1 原 IPB017N06N3G 勿替换为 IPB017N03N3G", "no_change"),
        ("Q1 原 IPB017N06N3G 别换成 IPB017N03N3G", "no_change"),
        ("Q1 变更待定，原 IPB017N06N3G 替换 IPB017N03N3G", "uncertain"),
        ("Q1 替代方案待评估：IPB017N06N3G -> IPB017N03N3G", "uncertain"),
        ("Q1 原 IPB017N06N3G 尚未替换为 IPB017N03N3G", "uncertain"),
        ("Q1 原 IPB017N06N3G 待评审是否换成 IPB017N03N3G", "uncertain"),
    ],
)
def test_classify_bom_note_expanded_negation_and_uncertainty(
    note: str, expected_class: str
) -> None:
    assert classify_bom_note(note) == expected_class
    assert parse_bom_note(note) is None


@pytest.mark.parametrize(
    "note",
    [
        "不锈钢外壳，Q1 原 IPB017N06N3G 换成 IPB017N03N3G",
        "不含铅工艺，Q1 原 IPB017N06N3G 换成 IPB017N03N3G",
        "Q1 领料若干，原 IPB017N06N3G 换成 IPB017N03N3G",
    ],
)
def test_materials_and_ruogan_do_not_false_trigger_negation(note: str) -> None:
    assert classify_bom_note(note) == "change"
    item = parse_bom_note(note)
    assert item is not None
    assert item.old_part_number == "IPB017N06N3G"
    assert item.new_part_number == "IPB017N03N3G"


def test_criticality_safety_alias_non_standard_and_negated_safety() -> None:
    safety_note = parse_bom_note("F1 安全件 FUSE-250V-5A 替换为 FUSE-250V-3A")
    assert safety_note is not None
    assert safety_note.criticality == "safety"

    non_std_cn = parse_bom_note("Q1 非标件 A1B2C3 换成 D4E5F6")
    assert non_std_cn is not None
    assert non_std_cn.criticality == "standard"

    non_std_en = parse_bom_note("Q1 non-standard A1B2C3 replaced by D4E5F6")
    assert non_std_en is not None
    assert non_std_en.criticality == "standard"

    assert parse_bom_note("F1 非安全 FUSE-250V-5A 替换为 FUSE-250V-3A") is None
    assert parse_bom_note("F1 not safety FUSE-250V-5A replaced by FUSE-250V-3A") is None


@pytest.mark.parametrize(
    "note",
    [
        "Q1 不用 A1B2C3 替换 D4E5F6",
        "Q1 可以 A1B2C3 替换 D4E5F6",
        "Q1 备用 A1B2C3 替换 D4E5F6",
        "Q1 以后 A1B2C3 替换 D4E5F6",
    ],
)
def test_instrumental_prefix_does_not_match_false_substrings(note: str) -> None:
    assert parse_bom_note(note) is None


def test_resolve_note_direction_checks_exact_token_spans() -> None:
    note = "库存 A0B1C2，Q1 用 30V 新料 D4E5F6 替换 60V 旧料 A1B2C3"
    assert resolve_note_direction(note, "A1B2C3", "D4E5F6") == "old_to_new"
    assert resolve_note_direction(note, "D4E5F6", "A1B2C3") == "new_to_old"
    assert (
        resolve_note_direction("库存 A0B1C2，Q1 A1B2C3 替换 D4E5F6", "A1B2C3", "D4E5F6")
        is None
    )


@pytest.mark.parametrize(
    "note",
    [
        "Q1 原 A1B2C3 换成 D4E5F6，其余保持原样",
        "Q1 沿用原 A1B2C3 封装，芯片换成 D4E5F6",
        "Q1 没有问题的 A1B2C3 换成 D4E5F6",
        "Q1 原 A1B2C3 换成 D4E5F6，Q2 未变更",
    ],
)
def test_no_change_clause_never_swallows_real_substitution(note: str) -> None:
    assert classify_bom_note(note) == "change"
    item = parse_bom_note(note)
    assert item is not None
    assert item.refdes == "Q1"
    assert item.old_part_number == "A1B2C3"
    assert item.new_part_number == "D4E5F6"


def test_three_part_note_with_trailing_keep_unchanged_is_not_no_change() -> None:
    note = "库存 A0B1C2，Q1 用 30V 新料 D4E5F6 替换 60V 旧料 A1B2C3，其余保持原样"
    assert classify_bom_note(note) == "unparseable"


def test_voltage_transition_words_preserve_old_new_direction() -> None:
    downgrade = parse_bom_note("Q1 用 D4E5F6 替换 A1B2C3，60V 降为 30V")
    assert downgrade is not None
    assert downgrade.old_part_number == "A1B2C3"
    assert downgrade.new_part_number == "D4E5F6"
    assert downgrade.old_voltage_rating_v == 60.0
    assert downgrade.new_voltage_rating_v == 30.0
    hits = evaluate_bom_changes([downgrade])
    assert any(
        h.rule_id == "bom.voltage_rating_downgraded" and h.severity == "hard"
        for h in hits
    )

    upgrade = parse_bom_note("Q1 用 D4E5F6 替换 A1B2C3，30V 升至 60V")
    assert upgrade is not None
    assert upgrade.old_voltage_rating_v == 30.0
    assert upgrade.new_voltage_rating_v == 60.0
    assert evaluate_bom_changes([upgrade]) == []


def test_bare_safety_compounds_do_not_trigger_safety_hard_rule() -> None:
    for note in (
        "Q1 安全库存 A1B2C3 替换为 D4E5F6",
        "Q1 安全性测试 A1B2C3 替换为 D4E5F6",
    ):
        item = parse_bom_note(note)
        assert item is not None
        assert item.criticality == "standard"
        assert evaluate_bom_changes([item]) == []

    for note in (
        "F1 安全件 A1B2C3 替换为 D4E5F6",
        "F1 安全器件 A1B2C3 替换为 D4E5F6",
        "F1 安全元器件 A1B2C3 替换为 D4E5F6",
    ):
        item = parse_bom_note(note)
        assert item is not None
        assert item.criticality == "safety"
        assert any(
            h.rule_id == "bom.safety_part_changed" for h in evaluate_bom_changes([item])
        )


@pytest.mark.parametrize(
    "note",
    [
        "Q1 不锈钢外壳 A1B2C3 替换为 D4E5F6",
        "Q1 不含铅工艺 A1B2C3 替换为 D4E5F6",
        "Q1 不合格批次 A1B2C3 替换为 D4E5F6",
    ],
)
def test_same_clause_material_and_quality_compounds_do_not_negate_change(
    note: str,
) -> None:
    assert classify_bom_note(note) == "change"
    item = parse_bom_note(note)
    assert item is not None
    assert item.old_part_number == "A1B2C3"
    assert item.new_part_number == "D4E5F6"


@pytest.mark.parametrize(
    "note",
    [
        "Q1 A1B2C3 will not be replaced by D4E5F6",
        "Q1 A1B2C3 never be replaced by D4E5F6",
        "Q1 A1B2C3 without being replaced by D4E5F6",
    ],
)
def test_english_negated_change_stays_no_change(note: str) -> None:
    assert classify_bom_note(note) == "no_change"
    assert parse_bom_note(note) is None


@pytest.mark.parametrize(
    ("note", "old_voltage", "new_voltage"),
    [
        ("Q1 用 D4E5F6 替换 A1B2C3，60V 降低至 30V", 60.0, 30.0),
        ("Q1 用 D4E5F6 替换 A1B2C3，30V 提高到 60V", 30.0, 60.0),
        ("Q1 用 D4E5F6 替换 A1B2C3，60V 下降到 30V", 60.0, 30.0),
        ("Q1 用 D4E5F6 替换 A1B2C3，30V 上升至 60V", 30.0, 60.0),
    ],
)
def test_voltage_transition_words_cover_common_forms(
    note: str, old_voltage: float, new_voltage: float
) -> None:
    item = parse_bom_note(note)
    assert item is not None
    assert item.old_voltage_rating_v == old_voltage
    assert item.new_voltage_rating_v == new_voltage
    hits = evaluate_bom_changes([item])
    if old_voltage > new_voltage:
        assert any(
            h.rule_id == "bom.voltage_rating_downgraded" and h.severity == "hard"
            for h in hits
        )
    else:
        assert hits == []
