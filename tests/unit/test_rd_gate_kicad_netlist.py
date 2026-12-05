"""Unit tests for the KiCad `.net` S-expression netlist parser."""

from __future__ import annotations

from pathlib import Path

import pytest

from services.rd_gate.domain.netlist_diff import diff_netlists
from services.rd_gate.plugins.netlist_diff.csv import parse_netlist_csv
from services.rd_gate.plugins.netlist_diff.kicad import parse_kicad_netlist
from services.rd_gate.plugins.netlist_diff.service import detect_netlist_format

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = REPO_ROOT / "examples" / "netlist-diff"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("board.net", "kicad"),
        ("BOARD.KICAD_NET", "kicad"),
        ("board.csv", "csv"),
    ],
)
def test_detect_netlist_format_by_suffix(name: str, expected: str) -> None:
    assert detect_netlist_format(name) == expected


def test_detect_unknown_suffix_raises() -> None:
    with pytest.raises(ValueError, match="cannot detect netlist format"):
        detect_netlist_format("board.txt")


def test_parse_components_nets_and_pn_property() -> None:
    text = """
    (kicad_netlist (version 20220217)
      (design (source "demo.kicad_sch"))
      (components
        (comp (ref "U1") (value "STM32") (footprint "LQFP-64")
          (property "PN" "MFR-STM32"))
        (comp (ref "R1") (value "10k") (footprint "0603"))
      )
      (libparts (libpart (lib "Device") (part "R")))
      (libraries (library (logical "Device")))
      (nets
        (net (code 1) (name "VIN")
          (node (ref "U1") (pin "VIN")))
        (net (code 2) (name "GND")
          (node (ref "U1") (pin "GND"))
          (node (ref "R1") (pin "1")))
      )
    )
    """

    document = parse_kicad_netlist(text)

    assert len(document.pins) == 3
    first = document.find_pin("U1", "VIN")
    assert first is not None
    assert first.net == "VIN"
    assert first.part_number == "MFR-STM32"
    assert first.package == "LQFP-64"
    assert first.net_class is None
    assert first.voltage is None
    resistor = document.find_pin("R1", "1")
    assert resistor is not None
    assert resistor.part_number == "10k"
    assert resistor.package == "0603"


def test_parse_value_fallback_and_direct_pn_tag() -> None:
    text = """
    (kicad_netlist
      (components
        (comp (ref "C1") (value "100nF") (footprint "0603"))
        (comp (ref "C2") (value "value") (pn "DIRECT")))
      (nets
        (net (name "GND")
          (node (ref "C1") (pin "1"))
          (node (ref "C2") (pin "1")))))
    """

    document = parse_kicad_netlist(text)

    cap1 = document.find_pin("C1", "1")
    cap2 = document.find_pin("C2", "1")
    assert cap1 is not None and cap1.part_number == "100nF"
    assert cap2 is not None and cap2.part_number == "DIRECT"


def test_parse_quoted_strings_and_escapes() -> None:
    text = r"""
    (kicad_netlist
      (components
        (comp (ref "U1") (value "A \"quoted\" \\ part")))
      (nets
        (net (name "NET\"1")
          (node (ref "U1") (pin "1")))))
    """

    document = parse_kicad_netlist(text)

    assert len(document.pins) == 1
    pin = document.pins[0]
    assert pin.net == 'NET"1'
    assert pin.part_number == 'A "quoted" \\ part'


def test_parse_unknown_component_node_gets_empty_metadata() -> None:
    text = """
    (kicad_netlist
      (components (comp (ref "U1") (value "X")))
      (nets (net (name "VIN") (node (ref "Q9") (pin "1")))))
    """

    document = parse_kicad_netlist(text)

    assert document.pins[0].part_number == ""
    assert document.pins[0].package == ""


def test_parse_missing_ref_raises() -> None:
    text = """
    (kicad_netlist
      (components (comp (value "X")))
      (nets (net (name "VIN"))))
    """

    with pytest.raises(ValueError, match="component #1: missing ref"):
        parse_kicad_netlist(text)


def test_parse_missing_pin_raises() -> None:
    text = """
    (kicad_netlist
      (components (comp (ref "U1") (value "X")))
      (nets (net (name "VIN") (node (ref "U1")))))
    """

    with pytest.raises(ValueError, match="missing pin"):
        parse_kicad_netlist(text)


def test_parse_missing_net_name_raises() -> None:
    text = """
    (kicad_netlist
      (components (comp (ref "U1") (value "X")))
      (nets (net (node (ref "U1") (pin "1")))))
    """

    with pytest.raises(ValueError, match="net #1: missing name"):
        parse_kicad_netlist(text)


def test_parse_missing_section_raises() -> None:
    text = """
    (kicad_netlist
      (components (comp (ref "U1") (value "X"))))
    """

    with pytest.raises(ValueError, match="missing 'nets' section"):
        parse_kicad_netlist(text)


def test_parse_unbalanced_parentheses_raises() -> None:
    with pytest.raises(ValueError, match="unbalanced parentheses"):
        parse_kicad_netlist("(kicad_netlist (components")


def test_parse_unexpected_closing_parenthesis_raises() -> None:
    with pytest.raises(ValueError, match="unexpected"):
        parse_kicad_netlist("(kicad_netlist) )")


def test_parse_non_kicad_root_raises() -> None:
    with pytest.raises(ValueError, match="not a KiCad netlist"):
        parse_kicad_netlist("(something (else 1))")


def test_parse_empty_text_raises() -> None:
    with pytest.raises(ValueError, match="empty"):
        parse_kicad_netlist("   \n  ")


def test_parse_duplicate_pin_raises() -> None:
    text = """
    (kicad_netlist
      (components (comp (ref "U1") (value "X")))
      (nets
        (net (name "VIN") (node (ref "U1") (pin "1")))
        (net (name "GND") (node (ref "U1") (pin "1")))))
    """

    with pytest.raises(ValueError, match="duplicate pin U1.1"):
        parse_kicad_netlist(text)


def test_parse_duplicate_component_ref_raises() -> None:
    text = """
    (kicad_netlist
      (components
        (comp (ref "U1") (value "A"))
        (comp (ref "U1") (value "B")))
      (nets (net (name "VIN") (node (ref "U1") (pin "1")))))
    """

    with pytest.raises(ValueError, match="duplicate component ref 'U1'"):
        parse_kicad_netlist(text)


def test_kicad_and_csv_produce_identical_diff() -> None:
    old_net = """
    (kicad_netlist
      (components (comp (ref "U1") (value "MFR") (footprint "LQFP-64")))
      (nets
        (net (name "SIG") (node (ref "U1") (pin "1")))
        (net (name "GND") (node (ref "U1") (pin "2")))))
    """
    new_net = """
    (kicad_netlist
      (components (comp (ref "U1") (value "MFR") (footprint "LQFP-64")))
      (nets
        (net (name "VIN") (node (ref "U1") (pin "1")))
        (net (name "GND") (node (ref "U1") (pin "2")))))
    """
    old_csv = (
        "refdes,pin,net,part_number,package,net_class,voltage\n"
        "U1,1,SIG,MFR,LQFP-64,,\n"
        "U1,2,GND,MFR,LQFP-64,,\n"
    )
    new_csv = (
        "refdes,pin,net,part_number,package,net_class,voltage\n"
        "U1,1,VIN,MFR,LQFP-64,,\n"
        "U1,2,GND,MFR,LQFP-64,,\n"
    )

    kicad_result = diff_netlists(
        parse_kicad_netlist(old_net),
        parse_kicad_netlist(new_net),
    )
    csv_result = diff_netlists(
        parse_netlist_csv(old_csv),
        parse_netlist_csv(new_csv),
    )

    assert kicad_result == csv_result
    assert [finding.rule_id for finding in kicad_result.findings] == [
        "netlist.power_rail_reassigned"
    ]


def test_example_netlist_core_findings_are_stable() -> None:
    old = parse_kicad_netlist((EXAMPLES / "old.net").read_text(encoding="utf-8"))
    new = parse_kicad_netlist((EXAMPLES / "new.net").read_text(encoding="utf-8"))

    first = diff_netlists(old, new)
    second = diff_netlists(old, new)

    assert first == second
    assert [finding.rule_id for finding in first.findings] == [
        "netlist.package_incompatible",
        "netlist.pin_became_unconnected",
        "netlist.power_rail_reassigned",
        "netlist.package_changed",
        "netlist.component_added",
        "netlist.component_removed",
    ]
    assert first.summary == {"total": 6, "hard": 3, "warn": 1, "info": 2}
