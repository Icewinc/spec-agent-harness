"""Unit tests for the deterministic Pin-to-Pin substitution rules."""

from __future__ import annotations

import json

import pytest

from services.rd_gate.domain.assess import assess_inputs, collect_payload_changes
from services.rd_gate.domain.bom_rules import (
    BomChangeItem,
    Criticality,
    evaluate_bom_changes,
)
from services.rd_gate.domain.dvt_rules import RuleHit
from services.rd_gate.domain.pin_to_pin import (
    ComponentSpec,
    PinToPinLibrary,
    check_pin_to_pin_changes,
    collect_bom_changes,
    evaluate_pin_to_pin,
)
from services.rd_gate.seeds.dvt import load_dvt_limits
from services.rd_gate.seeds.pin_to_pin import (
    load_pin_to_pin_library,
    parse_pin_to_pin_library,
)


def _spec(part: str = "OLD", **overrides: object) -> ComponentSpec:
    values: dict[str, object] = {
        "part_number": part,
        "manufacturer": "Acme Semi",
        "package": "SOIC-8",
        "pin_count": 8,
        "voltage_max_v": 36.0,
        "current_max_a": 1.0,
        "temp_min_c": -40.0,
        "temp_max_c": 125.0,
        "rohs": True,
        "safety": False,
    }
    values.update(overrides)
    return ComponentSpec.model_validate(values)


def _change(
    old: str,
    new: str,
    criticality: Criticality = "standard",
) -> BomChangeItem:
    return BomChangeItem.model_validate(
        {
            "refdes": "U1",
            "criticality": criticality,
            "old_part_number": old,
            "new_part_number": new,
        }
    )


def _library(*specs: ComponentSpec) -> PinToPinLibrary:
    return PinToPinLibrary(
        source="test",
        rev="1",
        parts={spec.part_number: spec for spec in specs},
    )


def _rule_ids(hits: list[RuleHit]) -> list[str]:
    return [hit.rule_id for hit in hits]


def test_package_incompatible_positive_and_negative() -> None:
    old = _spec("OLD")
    different = _spec("NEW", package="QFN-8")
    same = _spec("NEW")

    assert _rule_ids(evaluate_pin_to_pin(old, different, criticality="standard")) == [
        "pin_to_pin.package_incompatible"
    ]
    assert evaluate_pin_to_pin(old, same, criticality="standard") == []


def test_pin_count_mismatch_positive_and_negative() -> None:
    old = _spec("OLD")

    assert _rule_ids(
        evaluate_pin_to_pin(old, _spec("NEW", pin_count=16), criticality="standard")
    ) == ["pin_to_pin.pin_count_mismatch"]
    assert (
        evaluate_pin_to_pin(old, _spec("NEW", pin_count=8), criticality="standard")
        == []
    )


def test_voltage_below_and_equal_boundary() -> None:
    old = _spec("OLD", voltage_max_v=36.0)

    assert _rule_ids(
        evaluate_pin_to_pin(
            old, _spec("NEW", voltage_max_v=30.0), criticality="standard"
        )
    ) == ["pin_to_pin.voltage_below"]
    assert (
        evaluate_pin_to_pin(
            old, _spec("NEW", voltage_max_v=36.0), criticality="standard"
        )
        == []
    )
    assert (
        evaluate_pin_to_pin(
            old, _spec("NEW", voltage_max_v=50.0), criticality="standard"
        )
        == []
    )


def test_temp_range_narrower_positive_and_negative() -> None:
    old = _spec("OLD", temp_min_c=-40.0, temp_max_c=125.0)
    narrower_min = _spec("NEW", temp_min_c=-20.0, temp_max_c=125.0)
    narrower_max = _spec("NEW", temp_min_c=-40.0, temp_max_c=105.0)
    equal = _spec("NEW", temp_min_c=-40.0, temp_max_c=125.0)
    wider = _spec("NEW", temp_min_c=-55.0, temp_max_c=150.0)

    assert _rule_ids(
        evaluate_pin_to_pin(old, narrower_min, criticality="standard")
    ) == ["pin_to_pin.temp_range_narrower"]
    assert _rule_ids(
        evaluate_pin_to_pin(old, narrower_max, criticality="standard")
    ) == ["pin_to_pin.temp_range_narrower"]
    assert evaluate_pin_to_pin(old, equal, criticality="standard") == []
    assert evaluate_pin_to_pin(old, wider, criticality="standard") == []


def test_current_below_and_equal_boundary() -> None:
    old = _spec("OLD", current_max_a=2.0)

    assert _rule_ids(
        evaluate_pin_to_pin(
            old, _spec("NEW", current_max_a=1.0), criticality="standard"
        )
    ) == ["pin_to_pin.current_below"]
    assert (
        evaluate_pin_to_pin(
            old, _spec("NEW", current_max_a=2.0), criticality="standard"
        )
        == []
    )
    assert (
        evaluate_pin_to_pin(
            old, _spec("NEW", current_max_a=3.0), criticality="standard"
        )
        == []
    )


def test_rohs_lost_positive_and_negative() -> None:
    old = _spec("OLD", rohs=True)

    assert _rule_ids(
        evaluate_pin_to_pin(old, _spec("NEW", rohs=False), criticality="standard")
    ) == ["pin_to_pin.rohs_lost"]
    assert (
        evaluate_pin_to_pin(old, _spec("NEW", rohs=True), criticality="standard") == []
    )
    assert (
        evaluate_pin_to_pin(
            _spec("OLD", rohs=False),
            _spec("NEW", rohs=False),
            criticality="standard",
        )
        == []
    )


def test_safety_lost_for_flagged_part_and_safety_criticality() -> None:
    flagged_old = _spec("OLD", safety=True)

    assert _rule_ids(
        evaluate_pin_to_pin(
            flagged_old, _spec("NEW", safety=False), criticality="standard"
        )
    ) == ["pin_to_pin.safety_lost"]
    assert _rule_ids(
        evaluate_pin_to_pin(
            _spec("OLD", safety=False),
            _spec("NEW", safety=False),
            criticality="safety",
        )
    ) == ["pin_to_pin.safety_lost"]
    assert (
        evaluate_pin_to_pin(
            flagged_old, _spec("NEW", safety=True), criticality="standard"
        )
        == []
    )
    assert (
        evaluate_pin_to_pin(
            _spec("OLD", safety=False),
            _spec("NEW", safety=False),
            criticality="standard",
        )
        == []
    )


def test_safety_lost_message_matches_the_trigger_reason() -> None:
    flagged = evaluate_pin_to_pin(
        _spec("OLD", safety=True),
        _spec("NEW", safety=False),
        criticality="standard",
    )[0]
    assert "lost the safety qualification declared by OLD" in flagged.message

    criticality_only = evaluate_pin_to_pin(
        _spec("OLD", safety=False),
        _spec("NEW", safety=False),
        criticality="safety",
    )[0]
    assert "not safety-qualified for a safety-critical substitution" in (
        criticality_only.message
    )
    assert "lost the safety qualification declared" not in (criticality_only.message)


def test_unknown_part_is_warn_for_standard_and_hard_for_safety() -> None:
    known = _spec("KNOWN")

    standard = evaluate_pin_to_pin(None, known, criticality="standard")
    assert _rule_ids(standard) == ["pin_to_pin.unknown_part"]
    assert standard[0].severity == "warn"

    safety = evaluate_pin_to_pin(known, None, criticality="safety")
    assert _rule_ids(safety) == ["pin_to_pin.unknown_safety_part"]
    assert safety[0].severity == "hard"


def test_unknown_part_does_not_run_numeric_rules() -> None:
    different = _spec("NEW", package="QFN-8", pin_count=16)

    hits = evaluate_pin_to_pin(None, different, criticality="standard")

    assert _rule_ids(hits) == ["pin_to_pin.unknown_part"]


def test_check_changes_preserves_change_order_and_sorts_rules() -> None:
    old = _spec(
        "OLD",
        package="P",
        pin_count=8,
        voltage_max_v=36.0,
        current_max_a=2.0,
        temp_min_c=-40.0,
        temp_max_c=125.0,
        rohs=True,
        safety=True,
    )
    new = _spec(
        "NEW",
        package="Q",
        pin_count=6,
        voltage_max_v=30.0,
        current_max_a=1.0,
        temp_min_c=-20.0,
        temp_max_c=105.0,
        rohs=False,
        safety=False,
    )
    library = _library(old, new, _spec("SAFE-OLD"), _spec("SAFE-NEW"))

    hits = check_pin_to_pin_changes(
        [_change("OLD", "NEW"), _change("SAFE-OLD", "SAFE-NEW")],
        library,
    )

    assert _rule_ids(hits) == [
        "pin_to_pin.current_below",
        "pin_to_pin.package_incompatible",
        "pin_to_pin.pin_count_mismatch",
        "pin_to_pin.rohs_lost",
        "pin_to_pin.safety_lost",
        "pin_to_pin.temp_range_narrower",
        "pin_to_pin.voltage_below",
    ]


def test_check_changes_keeps_one_change_before_the_next() -> None:
    library = load_pin_to_pin_library()

    hits = check_pin_to_pin_changes(
        [
            _change("ACME-BUCK-3A", "BETA-BUCK-3A"),
            _change("ACME-MOS-60V", "BETA-MOS-30V"),
        ],
        library,
    )

    assert _rule_ids(hits) == [
        "pin_to_pin.package_incompatible",
        "pin_to_pin.voltage_below",
    ]


def test_library_lookup_is_exact_and_normalised() -> None:
    library = load_pin_to_pin_library()

    assert library.lookup(" acme-reg-5v ") is not None
    assert library.lookup("ACME-REG-5V") is not None
    assert library.lookup("ACME-REG") is None


def test_seed_loads_and_covers_required_scenarios() -> None:
    library = load_pin_to_pin_library()

    assert library.rev == "2026.1"
    assert library.source
    assert len(library.parts) >= 14

    cases: list[tuple[str, str, Criticality, list[str]]] = [
        ("ACME-REG-5V", "BETA-REG-5V", "standard", []),
        (
            "ACME-BUCK-3A",
            "BETA-BUCK-3A",
            "standard",
            ["pin_to_pin.package_incompatible"],
        ),
        (
            "ACME-MOS-60V",
            "BETA-MOS-30V",
            "standard",
            ["pin_to_pin.voltage_below"],
        ),
        (
            "ACME-IC-WIDE",
            "BETA-IC-NARROW",
            "standard",
            ["pin_to_pin.temp_range_narrower"],
        ),
        (
            "ACME-LDO-2A",
            "BETA-LDO-1A",
            "standard",
            ["pin_to_pin.current_below"],
        ),
        (
            "ACME-CAP-ROHS",
            "BETA-CAP-LEADED",
            "standard",
            ["pin_to_pin.rohs_lost"],
        ),
        (
            "ACME-FUSE-SAFE",
            "BETA-FUSE-SAFE",
            "safety",
            [],
        ),
        (
            "ACME-FUSE-SAFE",
            "BETA-FUSE-NOSAFE",
            "safety",
            ["pin_to_pin.safety_lost"],
        ),
    ]
    for old_part, new_part, criticality, expected in cases:
        old = library.lookup(old_part)
        new = library.lookup(new_part)
        assert old is not None and new is not None
        hits = evaluate_pin_to_pin(old, new, criticality=criticality)
        assert _rule_ids(hits) == expected


def test_seed_loader_rejects_invalid_json_and_schema() -> None:
    with pytest.raises(ValueError):
        parse_pin_to_pin_library("{not json")
    with pytest.raises(ValueError):
        parse_pin_to_pin_library(json.dumps({"source": "x", "rev": "1", "parts": {}}))


def test_library_rejects_unnormalised_keys() -> None:
    spec = _spec("ACME-REG-5V").model_dump()

    with pytest.raises(ValueError, match="must be normalised"):
        parse_pin_to_pin_library(
            json.dumps({"source": "x", "rev": "1", "parts": {"acme-reg-5v": spec}})
        )


def test_library_rejects_key_part_number_mismatch() -> None:
    spec = _spec("OTHER-PART").model_dump()

    with pytest.raises(ValueError, match="does not match ComponentSpec.part_number"):
        parse_pin_to_pin_library(
            json.dumps({"source": "x", "rev": "1", "parts": {"ACME-REG-5V": spec}})
        )


def test_component_spec_rejects_invalid_ranges() -> None:
    with pytest.raises(ValueError, match="temp_min_c must be below temp_max_c"):
        _spec("BAD", temp_min_c=125.0, temp_max_c=125.0)
    with pytest.raises(ValueError):
        _spec("BAD", pin_count=0)


@pytest.mark.parametrize(
    "field",
    ["voltage_max_v", "current_max_a", "temp_min_c", "temp_max_c"],
)
def test_component_spec_rejects_non_finite_numbers(field: str) -> None:
    with pytest.raises(ValueError, match="must be finite"):
        _spec("BAD", **{field: float("inf")})


def test_collect_bom_changes_merges_structured_and_note_changes() -> None:
    payload = {
        "bom_diff": [
            {
                "refdes": "Q1",
                "criticality": "standard",
                "old_part_number": "ACME-MOS-60V",
                "new_part_number": "BETA-MOS-30V",
            }
        ],
        "bom_notes": ["Q1 原 IPB017N06N3G 换成 IPB017N03N3G，60V→30V"],
    }

    changes = collect_bom_changes(payload)

    assert len(changes) == 2
    assert changes[0].old_part_number == "ACME-MOS-60V"
    assert changes[1].old_part_number == "IPB017N06N3G"


def test_collect_bom_changes_deduplicates_structured_and_note_sources() -> None:
    payload = {
        "bom_diff": [
            {
                "refdes": "Q1",
                "criticality": "standard",
                "old_part_number": "IPB017N06N3G",
                "new_part_number": "IPB017N03N3G",
            }
        ],
        "bom_notes": ["Q1 原 IPB017N06N3G 换成 IPB017N03N3G，60V→30V"],
    }

    changes = collect_bom_changes(payload)

    assert len(changes) == 1
    assert changes[0].old_part_number == "IPB017N06N3G"


def test_safety_change_in_diff_and_note_runs_rules_once() -> None:
    payload = {
        "bom_diff": [
            {
                "refdes": "F1",
                "criticality": "safety",
                "old_part_number": "FUSE-250V-5A",
                "new_part_number": "FUSE-250V-3A",
            }
        ],
        "bom_notes": ["F1 安规件 FUSE-250V-5A 替换为 FUSE-250V-3A"],
    }

    merged = collect_payload_changes(payload)
    assert len(merged.changes) == 1
    assert merged.changes[0].criticality == "safety"
    assert merged.parse_incomplete is False

    assessment = assess_inputs("smps_dvt_release", payload, load_dvt_limits())
    bom_safety_hits = [
        hit for hit in assessment.rule_hits if hit.rule_id == "bom.safety_part_changed"
    ]
    assert len(bom_safety_hits) == 1

    pin_hits = check_pin_to_pin_changes(
        collect_bom_changes(payload), load_pin_to_pin_library()
    )
    unknown_safety_hits = [
        hit for hit in pin_hits if hit.rule_id == "pin_to_pin.unknown_safety_part"
    ]
    assert len(unknown_safety_hits) == 1


def test_note_criticality_upgrades_standard_diff_entry() -> None:
    payload = {
        "bom_diff": [
            {
                "refdes": "F1",
                "criticality": "standard",
                "old_part_number": "ACME-REG-5V",
                "new_part_number": "BETA-REG-5V",
            }
        ],
        "bom_notes": ["F1 安规件 ACME-REG-5V 替换为 BETA-REG-5V"],
    }

    merged = collect_payload_changes(payload)
    assert len(merged.changes) == 1
    assert merged.changes[0].criticality == "safety"

    pin_hits = check_pin_to_pin_changes(
        collect_bom_changes(payload), load_pin_to_pin_library()
    )
    assert [hit.rule_id for hit in pin_hits] == ["pin_to_pin.safety_lost"]


def test_note_criticality_upgrades_unknown_part_to_safety_hard() -> None:
    payload = {
        "bom_diff": [
            {
                "refdes": "F2",
                "criticality": "standard",
                "old_part_number": "UNK1-SAFE-A",
                "new_part_number": "UNK2-SAFE-B",
            }
        ],
        "bom_notes": ["F2 安规件 UNK1-SAFE-A 替换为 UNK2-SAFE-B"],
    }

    merged = collect_payload_changes(payload)
    assert len(merged.changes) == 1
    assert merged.changes[0].criticality == "safety"

    pin_hits = check_pin_to_pin_changes(
        collect_bom_changes(payload), load_pin_to_pin_library()
    )
    assert [hit.rule_id for hit in pin_hits] == ["pin_to_pin.unknown_safety_part"]
    assert pin_hits[0].severity == "hard"


def test_duplicate_note_fills_voltage_and_triggers_downgrade() -> None:
    payload = {
        "bom_diff": [
            {
                "refdes": "Q1",
                "criticality": "standard",
                "old_part_number": "IPB017N06N3G",
                "new_part_number": "IPB017N03N3G",
            }
        ],
        "bom_notes": ["Q1 原 IPB017N06N3G 换成 IPB017N03N3G，60V→30V"],
    }

    merged = collect_payload_changes(payload)
    assert len(merged.changes) == 1
    assert merged.changes[0].old_voltage_rating_v == 60.0
    assert merged.changes[0].new_voltage_rating_v == 30.0

    assessment = assess_inputs("smps_dvt_release", payload, load_dvt_limits())
    assert "bom.voltage_rating_downgraded" in {
        hit.rule_id for hit in assessment.rule_hits
    }


def test_duplicate_note_fills_tolerance_and_triggers_loosening() -> None:
    payload = {
        "bom_diff": [
            {
                "refdes": "R12",
                "criticality": "key",
                "old_part_number": "RC0603FR-0710KL",
                "new_part_number": "RC0603JR-0710KL",
            }
        ],
        "bom_notes": [
            "R12 key RC0603FR-0710KL replaced by RC0603JR-0710KL, ±1% -> ±5%"
        ],
    }

    merged = collect_payload_changes(payload)
    assert len(merged.changes) == 1
    assert merged.changes[0].old_tolerance_pct == 1.0
    assert merged.changes[0].new_tolerance_pct == 5.0

    assessment = assess_inputs("smps_dvt_release", payload, load_dvt_limits())
    assert "bom.tolerance_loosened" in {hit.rule_id for hit in assessment.rule_hits}


def test_duplicate_entry_fills_alternates_for_key_part_check() -> None:
    sparse = {
        "refdes": "Q2",
        "criticality": "key",
        "old_part_number": "A1B2C3",
        "new_part_number": "D4E5F6",
        "alternates": [],
    }
    with_alternates = {
        **sparse,
        "alternates": ["D4E5F6", "A0B1C2"],
    }

    merged = collect_payload_changes({"bom_diff": [sparse, with_alternates]})
    assert len(merged.changes) == 1
    assert merged.changes[0].alternates == ["D4E5F6", "A0B1C2"]

    hits = evaluate_bom_changes(merged.changes)
    assert "bom.key_part_outside_alternates" not in {hit.rule_id for hit in hits}


def test_unparsed_bom_notes_still_mark_parse_incomplete() -> None:
    payload = {"bom_notes": ["Q1 替代方案待评估：IPB017N06N3G -> IPB017N03N3G"]}

    merged = collect_payload_changes(payload)
    assert merged.changes == []
    assert merged.parse_incomplete is True

    assessment = assess_inputs("smps_dvt_release", payload, load_dvt_limits())
    assert assessment.parse_incomplete is True
