"""Unit tests for the deterministic CSV netlist diff plugin."""

from __future__ import annotations

import pytest

from services.rd_gate.domain.netlist_diff import (
    NetClass,
    NetlistDocument,
    NetlistPin,
    diff_netlists,
    effective_net_class,
    infer_net_class,
    is_unconnected,
)
from services.rd_gate.plugins.netlist_diff.csv import parse_netlist_csv

HEADER = "refdes,pin,net,part_number,package,net_class,voltage\n"


def _pin(
    refdes: str,
    pin: str,
    net: str = "",
    part: str = "PART",
    package: str = "0603",
    net_class: NetClass | None = None,
    voltage: float | None = None,
) -> NetlistPin:
    return NetlistPin(
        refdes=refdes,
        pin=pin,
        net=net,
        part_number=part,
        package=package,
        net_class=net_class,
        voltage=voltage,
    )


def _doc(*pins: NetlistPin) -> NetlistDocument:
    return NetlistDocument(pins=list(pins))


def test_parse_accepts_bom_uppercase_header_and_blank_optional_cells() -> None:
    text = (
        "﻿ REFDES , PIN ,NET,PART_NUMBER,PACKAGE,NET_CLASS,VOLTAGE\n"
        " U1 , VIN ,VIN,STM32,LQFP-64,power,12\n"
        "C1,1,GND,GRM,0603,,\n"
    )

    document = parse_netlist_csv(text)

    assert len(document.pins) == 2
    first = document.pins[0]
    assert (first.refdes, first.pin, first.net) == ("U1", "VIN", "VIN")
    assert first.net_class == "power"
    assert first.voltage == 12.0
    second = document.pins[1]
    assert second.net_class is None
    assert second.voltage is None
    assert document.find_pin("C1", "1") is second
    assert document.find_pin("C1", "9") is None


def test_parse_missing_column_raises() -> None:
    text = "refdes,pin,net,part_number,package,net_class\nU1,1,VIN,P,0603,power\n"

    with pytest.raises(ValueError, match="missing required column"):
        parse_netlist_csv(text)


def test_parse_empty_netlist_raises() -> None:
    with pytest.raises(ValueError, match="empty"):
        parse_netlist_csv("")


def test_parse_empty_refdes_raises() -> None:
    text = HEADER + ",1,VIN,P,0603,power,\n"

    with pytest.raises(ValueError, match="refdes must not be empty"):
        parse_netlist_csv(text)


def test_parse_empty_pin_raises() -> None:
    text = HEADER + "U1,,VIN,P,0603,power,\n"

    with pytest.raises(ValueError, match="pin must not be empty"):
        parse_netlist_csv(text)


def test_parse_duplicate_pin_raises() -> None:
    text = HEADER + "U1,1,VIN,P,0603,power,\nU1,1,GND,P,0603,ground,\n"

    with pytest.raises(ValueError, match="line 3: duplicate pin U1.1"):
        parse_netlist_csv(text)


def test_parse_reports_physical_line_number_across_blank_lines() -> None:
    text = HEADER + "\nU1,1,VIN,P,0603,power,\nU1,1,GND,P,0603,ground,\n"

    with pytest.raises(ValueError, match="line 4: duplicate pin U1.1"):
        parse_netlist_csv(text)


def test_parse_invalid_net_class_raises() -> None:
    text = HEADER + "U1,1,VIN,P,0603,highvoltage,\n"

    with pytest.raises(ValueError, match="invalid net_class"):
        parse_netlist_csv(text)


def test_parse_invalid_voltage_raises() -> None:
    text = HEADER + "U1,1,VIN,P,0603,power,twelve\n"

    with pytest.raises(ValueError, match="invalid voltage"):
        parse_netlist_csv(text)


@pytest.mark.parametrize("raw", ["nan", "inf", "-inf", "Infinity"])
def test_parse_non_finite_voltage_raises(raw: str) -> None:
    text = HEADER + f"U1,1,VIN,P,0603,power,{raw}\n"

    with pytest.raises(ValueError, match="must be a finite number"):
        parse_netlist_csv(text)


@pytest.mark.parametrize(
    ("net", "expected"),
    [
        ("VIN", "power"),
        ("VOUT", "power"),
        ("+3V3", "power"),
        ("+5V", "power"),
        ("5V", "power"),
        ("1V8", "power"),
        ("VBUS", "power"),
        ("VDD", "power"),
        ("VDDA", "power"),
        ("VDDIO", "power"),
        ("VCC_3V3", "power"),
        ("AVDD", "power"),
        ("-12V", "power"),
        ("GND", "ground"),
        ("AGND", "ground"),
        ("GNDA", "ground"),
        ("VSS", "ground"),
        ("SENSE_DIV", "signal"),
        ("SW_NODE", "signal"),
        ("", "signal"),
    ],
)
def test_infer_net_class(net: str, expected: str) -> None:
    assert infer_net_class(net) == expected


def test_explicit_net_class_wins_over_inference() -> None:
    pin = _pin("U1", "1", net="VIN", net_class="signal")

    assert effective_net_class(pin) == "signal"


def test_is_unconnected() -> None:
    assert is_unconnected("")
    assert is_unconnected(" NC ")
    assert is_unconnected("nc")
    assert not is_unconnected("VIN")


def test_power_rail_reassigned_is_hard() -> None:
    old = _doc(_pin("U1", "1", net="VIN", net_class="power"))
    new = _doc(_pin("U1", "1", net="VOUT", net_class="power"))

    result = diff_netlists(old, new)

    finding = result.findings[0]
    assert finding.rule_id == "netlist.power_rail_reassigned"
    assert finding.severity == "hard"
    assert finding.refdes == "U1"
    assert finding.pin == "1"
    assert finding.old_value == "VIN"
    assert finding.new_value == "VOUT"


def test_power_rail_reassigned_detects_inferred_power() -> None:
    old = _doc(_pin("U1", "1", net="SENSE"))
    new = _doc(_pin("U1", "1", net="VIN"))

    result = diff_netlists(old, new)

    assert result.findings[0].rule_id == "netlist.power_rail_reassigned"
    assert result.findings[0].severity == "hard"


def test_power_rail_message_power_to_signal() -> None:
    old = _doc(_pin("U1", "1", net="VIN", net_class="power"))
    new = _doc(_pin("U1", "1", net="SENSE", net_class="signal"))

    result = diff_netlists(old, new)

    finding = result.findings[0]
    assert finding.rule_id == "netlist.power_rail_reassigned"
    assert "from power net 'VIN' to signal net 'SENSE'" in finding.message


def test_power_rail_message_power_to_ground() -> None:
    old = _doc(_pin("U1", "1", net="VIN", net_class="power"))
    new = _doc(_pin("U1", "1", net="GND", net_class="ground"))

    result = diff_netlists(old, new)

    finding = result.findings[0]
    assert finding.rule_id == "netlist.power_rail_reassigned"
    assert "from power net 'VIN' to ground net 'GND'" in finding.message


def test_power_rail_message_between_power_nets() -> None:
    old = _doc(_pin("U1", "1", net="VIN", net_class="power"))
    new = _doc(_pin("U1", "1", net="VOUT", net_class="power"))

    result = diff_netlists(old, new)

    finding = result.findings[0]
    assert finding.rule_id == "netlist.power_rail_reassigned"
    assert "between power nets from 'VIN' to 'VOUT'" in finding.message
    assert "power-relevant" not in finding.message


def test_power_rail_voltage_changed_is_hard() -> None:
    old = _doc(_pin("U1", "1", net="VIN", net_class="power", voltage=5.0))
    new = _doc(_pin("U1", "1", net="VIN", net_class="power", voltage=3.3))

    result = diff_netlists(old, new)

    finding = result.findings[0]
    assert finding.rule_id == "netlist.power_rail_voltage_changed"
    assert finding.severity == "hard"
    assert finding.old_value == "5"
    assert finding.new_value == "3.3"


def test_power_rail_voltage_removed_is_hard() -> None:
    old = _doc(_pin("U1", "1", net="VIN", net_class="power", voltage=5.0))
    new = _doc(_pin("U1", "1", net="VIN", net_class="power"))

    result = diff_netlists(old, new)

    finding = result.findings[0]
    assert finding.rule_id == "netlist.power_rail_voltage_changed"
    assert finding.severity == "hard"
    assert finding.old_value == "5"
    assert finding.new_value is None
    assert "lost its declared voltage" in finding.message


def test_power_rail_voltage_gained_is_hard() -> None:
    old = _doc(_pin("U1", "1", net="VIN", net_class="power"))
    new = _doc(_pin("U1", "1", net="VIN", net_class="power", voltage=3.3))

    result = diff_netlists(old, new)

    finding = result.findings[0]
    assert finding.rule_id == "netlist.power_rail_voltage_changed"
    assert finding.severity == "hard"
    assert finding.old_value is None
    assert finding.new_value == "3.3"
    assert "gained a declared voltage" in finding.message


def test_voltage_change_ignores_non_power_net() -> None:
    old = _doc(_pin("U1", "1", net="SENSE", voltage=5.0))
    new = _doc(_pin("U1", "1", net="SENSE", voltage=3.3))

    result = diff_netlists(old, new)

    assert result.findings == []


def test_pin_became_unconnected_is_hard() -> None:
    old = _doc(_pin("R1", "2", net="FB_DIV", net_class="signal"))
    new = _doc(_pin("R1", "2", net="NC", net_class="signal"))

    result = diff_netlists(old, new)

    finding = result.findings[0]
    assert finding.rule_id == "netlist.pin_became_unconnected"
    assert finding.severity == "hard"
    assert finding.refdes == "R1"
    assert finding.pin == "2"
    assert finding.new_value == "NC"


def test_new_unconnected_pin_is_warn() -> None:
    old = _doc(_pin("U1", "1", net="VIN", net_class="power"))
    new = _doc(
        _pin("U1", "1", net="VIN", net_class="power"),
        _pin("U1", "7", net=""),
    )

    result = diff_netlists(old, new)

    rules = {finding.rule_id: finding for finding in result.findings}
    assert rules["netlist.unconnected_pin"].severity == "warn"
    assert rules["netlist.unconnected_pin"].refdes == "U1"
    assert rules["netlist.unconnected_pin"].pin == "7"
    assert "netlist.pin_added" not in rules


def test_package_incompatible_when_part_and_package_change() -> None:
    old = _doc(_pin("Q1", "1", net="VIN", net_class="power", part="DMN2075U"))
    new = _doc(
        _pin(
            "Q1",
            "1",
            net="VIN",
            net_class="power",
            part="DMN2075U-7",
            package="SOT-323",
        )
    )

    result = diff_netlists(old, new)

    finding = result.findings[0]
    assert finding.rule_id == "netlist.package_incompatible"
    assert finding.severity == "hard"
    assert finding.old_value == "0603"
    assert finding.new_value == "SOT-323"


def test_package_changed_is_warn_when_part_is_same() -> None:
    old = _doc(_pin("C1", "1", net="VOUT", net_class="power", part="GRM"))
    new = _doc(
        _pin(
            "C1",
            "1",
            net="VOUT",
            net_class="power",
            part="GRM",
            package="1210",
        )
    )

    result = diff_netlists(old, new)

    finding = result.findings[0]
    assert finding.rule_id == "netlist.package_changed"
    assert finding.severity == "warn"


def test_part_number_changed_with_same_package_is_info() -> None:
    old = _doc(_pin("C1", "1", net="VOUT", net_class="power", part="GRM-A"))
    new = _doc(_pin("C1", "1", net="VOUT", net_class="power", part="GRM-B"))

    result = diff_netlists(old, new)

    finding = result.findings[0]
    assert finding.rule_id == "netlist.part_number_changed"
    assert finding.severity == "info"
    assert finding.old_value == "GRM-A"
    assert finding.new_value == "GRM-B"


def test_sparse_component_metadata_uses_first_non_empty() -> None:
    old = _doc(
        _pin("Q1", "1", net="VIN", net_class="power", part="", package=""),
        _pin("Q1", "2", net="SW", part="OLD", package="SOT-23"),
    )
    new = _doc(
        _pin("Q1", "1", net="VIN", net_class="power", part="", package=""),
        _pin("Q1", "2", net="SW", part="NEW", package="SOT-323"),
    )

    result = diff_netlists(old, new)

    rules = {finding.rule_id: finding for finding in result.findings}
    finding = rules["netlist.package_incompatible"]
    assert finding.severity == "hard"
    assert finding.pin == "1"
    assert finding.old_value == "SOT-23"
    assert finding.new_value == "SOT-323"


def test_sparse_component_metadata_still_detects_package_change() -> None:
    old = _doc(
        _pin("C1", "1", net="VOUT", net_class="power", part="", package=""),
        _pin("C1", "2", net="GND", net_class="ground", part="GRM", package="0603"),
    )
    new = _doc(
        _pin("C1", "1", net="VOUT", net_class="power", part="", package=""),
        _pin("C1", "2", net="GND", net_class="ground", part="GRM", package="1210"),
    )

    result = diff_netlists(old, new)

    finding = result.findings[0]
    assert finding.rule_id == "netlist.package_changed"
    assert finding.severity == "warn"


def test_inconsistent_metadata_resolves_to_first_non_empty_deterministically() -> None:
    old = _doc(
        _pin("U1", "1", net="VIN", net_class="power", part="A", package="0603"),
        _pin("U1", "2", net="SIG", part="B", package="0603"),
    )
    new = _doc(
        _pin("U1", "1", net="VIN", net_class="power", part="A", package="0603"),
        _pin("U1", "2", net="SIG", part="C", package="0603"),
    )

    result = diff_netlists(old, new)

    assert result.findings == []


def test_component_added_and_removed_are_info() -> None:
    old = _doc(_pin("Q2", "1", net="GATE", net_class="signal"))
    new = _doc(_pin("R2", "1", net="VOUT", net_class="power"))

    result = diff_netlists(old, new)

    by_rule = {finding.rule_id: finding for finding in result.findings}
    assert by_rule["netlist.component_added"].severity == "info"
    assert by_rule["netlist.component_added"].refdes == "R2"
    assert by_rule["netlist.component_removed"].severity == "info"
    assert by_rule["netlist.component_removed"].refdes == "Q2"


def test_pin_added_and_removed_are_info() -> None:
    old = _doc(
        _pin("U1", "1", net="VIN", net_class="power"),
        _pin("U1", "9", net="OLD"),
    )
    new = _doc(
        _pin("U1", "1", net="VIN", net_class="power"),
        _pin("U1", "2", net="NEW"),
    )

    result = diff_netlists(old, new)

    by_rule = {finding.rule_id: finding for finding in result.findings}
    assert by_rule["netlist.pin_added"].severity == "info"
    assert by_rule["netlist.pin_added"].pin == "2"
    assert by_rule["netlist.pin_removed"].severity == "info"
    assert by_rule["netlist.pin_removed"].pin == "9"


def test_signal_net_change_is_info() -> None:
    old = _doc(_pin("U1", "1", net="SIG_A", net_class="signal"))
    new = _doc(_pin("U1", "1", net="SIG_B", net_class="signal"))

    result = diff_netlists(old, new)

    finding = result.findings[0]
    assert finding.rule_id == "netlist.pin_net_changed"
    assert finding.severity == "info"
    assert finding.old_value == "SIG_A"
    assert finding.new_value == "SIG_B"


def test_findings_are_stably_sorted_and_summary_counts() -> None:
    old = _doc(
        _pin("U1", "1", net="VIN", net_class="power", voltage=5.0),
        _pin("Q1", "1", net="VIN", net_class="power", part="OLD"),
        _pin("R1", "2", net="FB_DIV", net_class="signal"),
        _pin("C9", "1", net="SIG", net_class="signal"),
    )
    new = _doc(
        _pin("U1", "1", net="VIN", net_class="power", voltage=3.3),
        _pin("Q1", "1", net="VIN", net_class="power", part="NEW", package="SOT"),
        _pin("R1", "2", net="NC"),
        _pin("C1", "1", net="VOUT", net_class="power"),
        _pin("R9", "1", net=""),
    )

    first = diff_netlists(old, new)
    second = diff_netlists(old, new)

    assert first == second
    severities = [finding.severity for finding in first.findings]
    assert severities == sorted(
        severities, key=lambda value: {"hard": 0, "warn": 1, "info": 2}[value]
    )
    hard_rules = [
        finding.rule_id for finding in first.findings if finding.severity == "hard"
    ]
    assert hard_rules == sorted(hard_rules)
    assert first.summary == {
        "total": len(first.findings),
        "hard": len(hard_rules),
        "warn": severities.count("warn"),
        "info": severities.count("info"),
    }
