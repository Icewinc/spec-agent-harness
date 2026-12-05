"""Unit tests for the real KiCad 6/7 `.net` export parser."""

from __future__ import annotations

from pathlib import Path

import pytest

from services.rd_gate.domain.netlist_diff import (
    NetlistDocument,
    NetlistPin,
    diff_netlists,
)
from services.rd_gate.plugins.netlist_diff.csv import parse_netlist_csv
from services.rd_gate.plugins.netlist_diff.kicad import parse_kicad_netlist
from services.rd_gate.plugins.netlist_diff.service import detect_netlist_format

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = REPO_ROOT / "examples" / "netlist-diff"


def _netlist(components: str, nets: str, version: str = "E") -> str:
    return (
        f'(export (version "{version}") '
        '(design (source "demo.kicad_sch")) '
        f"(components {components}) "
        f"(nets {nets}))"
    )


def _pin(document: NetlistDocument, refdes: str, pin: str) -> NetlistPin:
    found = document.find_pin(refdes, pin)
    assert found is not None
    return found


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


def test_parse_real_export_with_fields_and_properties() -> None:
    components = """
    (comp (ref "U1") (value "STM32") (footprint "Package_QFP:LQFP-64")
      (fields (field (name "PN") "MFR-STM32")))
    (comp (ref "R1") (value "10k") (footprint "Resistor_SMD:R_0603"))
    (comp (ref "C1") (value "100nF") (footprint "Capacitor_SMD:C_0603")
      (property (name "PN") (value "MFR-C1")))
    (comp (ref "C2") (value "100nF") (footprint "Capacitor_SMD:C_0603")
      (property "PN" "MFR-C2"))
    (comp (ref "C3") (value "100nF") (footprint "Capacitor_SMD:C_0603")
      (pn "MFR-C3"))
    """
    nets = """
    (net (code "1") (name "/Power/VIN")
      (node (ref "U1") (pin "VIN"))
      (node (ref "C1") (pin "1")))
    (net (code "2") (name "/Power/GND")
      (node (ref "U1") (pin "GND"))
      (node (ref "R1") (pin "1"))
      (node (ref "C2") (pin "1"))
      (node (ref "C3") (pin "1")))
    """

    document = parse_kicad_netlist(_netlist(components, nets))

    u1 = document.find_pin("U1", "VIN")
    assert u1 is not None
    assert u1.net == "/Power/VIN"
    assert u1.net_class == "power"
    assert u1.part_number == "MFR-STM32"
    assert u1.package == "Package_QFP:LQFP-64"
    assert u1.voltage is None
    assert _pin(document, "U1", "GND").net_class == "ground"
    assert _pin(document, "R1", "1").part_number == "10k"
    assert _pin(document, "C1", "1").part_number == "MFR-C1"
    assert _pin(document, "C2", "1").part_number == "MFR-C2"
    assert _pin(document, "C3", "1").part_number == "MFR-C3"


def test_parse_version_d_export_is_accepted() -> None:
    text = _netlist(
        '(comp (ref "U1") (value "X"))',
        '(net (name "GND") (node (ref "U1") (pin "1")))',
        version="D",
    )

    document = parse_kicad_netlist(text)

    assert document.pins[0].net == "GND"
    assert document.pins[0].net_class == "ground"


def test_parse_unsupported_export_version_raises() -> None:
    text = _netlist(
        '(comp (ref "U1") (value "X"))',
        '(net (name "GND") (node (ref "U1") (pin "1")))',
        version="F",
    )

    with pytest.raises(ValueError, match="unsupported KiCad netlist version"):
        parse_kicad_netlist(text)


def test_parse_legacy_kicad_netlist_root_raises() -> None:
    text = """
    (kicad_netlist (version 20220217)
      (components (comp (ref "U1") (value "X")))
      (nets (net (name "GND") (node (ref "U1") (pin "1")))))
    """

    with pytest.raises(ValueError, match="not a KiCad netlist"):
        parse_kicad_netlist(text)


def test_hierarchical_net_names_keep_identity_and_infer_class() -> None:
    components = '(comp (ref "U1") (value "STM32"))'
    nets = """
    (net (name "/GND") (node (ref "U1") (pin "1")))
    (net (name "/Keyboard/sheet1/3V3") (node (ref "U1") (pin "2")))
    (net (name "/Power/+5V") (node (ref "U1") (pin "3")))
    (net (name "/Signals/SDA") (node (ref "U1") (pin "4")))
    """

    document = parse_kicad_netlist(_netlist(components, nets))

    ground = document.find_pin("U1", "1")
    rail = document.find_pin("U1", "2")
    five_volt = document.find_pin("U1", "3")
    signal = document.find_pin("U1", "4")
    assert ground is not None and ground.net == "/GND"
    assert ground.net_class == "ground"
    assert rail is not None and rail.net == "/Keyboard/sheet1/3V3"
    assert rail.net_class == "power"
    assert five_volt is not None and five_volt.net == "/Power/+5V"
    assert five_volt.net_class == "power"
    assert signal is not None and signal.net == "/Signals/SDA"
    assert signal.net_class == "signal"


def test_unconnected_nets_map_to_nc_and_trigger_rules() -> None:
    components = '(comp (ref "J1") (value "Connector"))'
    old_nets = '(net (name "GND") (node (ref "J1") (pin "2")))'
    new_nets = """
    (net (name "unconnected-(J1-Pad2)") (node (ref "J1") (pin "2")))
    (net (name "unconnected-(J1-Pad3)") (node (ref "J1") (pin "3")))
    """

    old = parse_kicad_netlist(_netlist(components, old_nets))
    new = parse_kicad_netlist(_netlist(components, new_nets))
    result = diff_netlists(old, new)

    unconnected = _pin(new, "J1", "2")
    assert unconnected.net == "NC"
    assert unconnected.net_class == "signal"
    rules = {finding.rule_id: finding for finding in result.findings}
    assert rules["netlist.pin_became_unconnected"].severity == "hard"
    assert rules["netlist.unconnected_pin"].severity == "warn"


def test_pn_fields_change_with_same_value_is_package_incompatible() -> None:
    old = _netlist(
        """
        (comp (ref "Q1") (value "Q_NMOS")
          (footprint "Package_TO_SOT_SMD:SOT-23")
          (fields (field (name "PN") "DMN2075U")))
        """,
        '(net (name "/Power/VIN") (node (ref "Q1") (pin "1")))',
    )
    new = _netlist(
        """
        (comp (ref "Q1") (value "Q_NMOS")
          (footprint "Package_TO_SOT_SMD:SOT-323")
          (fields (field (name "PN") "DMN2075U-7")))
        """,
        '(net (name "/Power/VIN") (node (ref "Q1") (pin "1")))',
    )

    result = diff_netlists(
        parse_kicad_netlist(old),
        parse_kicad_netlist(new),
    )

    finding = result.findings[0]
    assert finding.rule_id == "netlist.package_incompatible"
    assert finding.severity == "hard"
    assert finding.refdes == "Q1"
    assert finding.old_value == "Package_TO_SOT_SMD:SOT-23"
    assert finding.new_value == "Package_TO_SOT_SMD:SOT-323"


def test_empty_pn_property_falls_back_to_value() -> None:
    old = _netlist(
        """
        (comp (ref "Q1") (value "VALUE-OLD") (footprint "SOT-23")
          (property (name "PN") (value "   ")))
        """,
        '(net (name "/Power/VIN") (node (ref "Q1") (pin "1")))',
    )
    new = _netlist(
        """
        (comp (ref "Q1") (value "VALUE-NEW") (footprint "SOT-323")
          (property (name "PN") (value "")))
        """,
        '(net (name "/Power/VIN") (node (ref "Q1") (pin "1")))',
    )

    old_document = parse_kicad_netlist(old)
    new_document = parse_kicad_netlist(new)
    assert _pin(old_document, "Q1", "1").part_number == "VALUE-OLD"
    assert _pin(new_document, "Q1", "1").part_number == "VALUE-NEW"

    result = diff_netlists(old_document, new_document)

    finding = result.findings[0]
    assert finding.rule_id == "netlist.package_incompatible"
    assert finding.severity == "hard"


def test_pn_property_is_stripped() -> None:
    text = _netlist(
        """
        (comp (ref "U1") (value "VALUE") (footprint "SOIC-8")
          (property (name "PN") (value "  MFR-X  ")))
        """,
        '(net (name "/Power/VIN") (node (ref "U1") (pin "1")))',
    )

    document = parse_kicad_netlist(text)

    assert _pin(document, "U1", "1").part_number == "MFR-X"


def test_parse_quoted_strings_and_escapes() -> None:
    text = r"""
    (export (version "E")
      (components (comp (ref "U1") (value "A \"quoted\" \\ part")))
      (nets (net (name "NET\"1") (node (ref "U1") (pin "1")))))
    """

    document = parse_kicad_netlist(text)

    assert len(document.pins) == 1
    pin = document.pins[0]
    assert pin.net == 'NET"1'
    assert pin.part_number == 'A "quoted" \\ part'


def test_parse_unknown_node_ref_raises() -> None:
    text = _netlist(
        '(comp (ref "U1") (value "X"))',
        '(net (name "VIN") (node (ref "Q9") (pin "1")))',
    )

    with pytest.raises(ValueError, match="is not defined in components"):
        parse_kicad_netlist(text)


def test_parse_missing_ref_raises() -> None:
    text = _netlist(
        '(comp (value "X"))',
        '(net (name "VIN"))',
    )

    with pytest.raises(ValueError, match="component #1: missing ref"):
        parse_kicad_netlist(text)


def test_parse_missing_pin_raises() -> None:
    text = _netlist(
        '(comp (ref "U1") (value "X"))',
        '(net (name "VIN") (node (ref "U1")))',
    )

    with pytest.raises(ValueError, match="missing pin"):
        parse_kicad_netlist(text)


def test_parse_missing_net_name_raises() -> None:
    text = _netlist(
        '(comp (ref "U1") (value "X"))',
        '(net (node (ref "U1") (pin "1")))',
    )

    with pytest.raises(ValueError, match="net #1: missing name"):
        parse_kicad_netlist(text)


def test_parse_missing_components_section_raises() -> None:
    text = """
    (export (version "E")
      (nets (net (name "VIN") (node (ref "U1") (pin "1")))))
    """

    with pytest.raises(ValueError, match="missing 'components' section"):
        parse_kicad_netlist(text)


def test_parse_missing_nets_section_raises() -> None:
    text = """
    (export (version "E")
      (components (comp (ref "U1") (value "X"))))
    """

    with pytest.raises(ValueError, match="missing 'nets' section"):
        parse_kicad_netlist(text)


def test_parse_unbalanced_parentheses_raises() -> None:
    with pytest.raises(ValueError, match="unbalanced parentheses"):
        parse_kicad_netlist('(export (version "E") (components')


def test_parse_unexpected_closing_parenthesis_raises() -> None:
    with pytest.raises(ValueError, match="unexpected"):
        parse_kicad_netlist('(export (version "E")) )')


def test_parse_non_kicad_root_raises() -> None:
    with pytest.raises(ValueError, match="not a KiCad netlist"):
        parse_kicad_netlist("(something (else 1))")


def test_parse_empty_text_raises() -> None:
    with pytest.raises(ValueError, match="empty"):
        parse_kicad_netlist("   \n  ")


def test_parse_duplicate_net_name_blocks_merge_nodes() -> None:
    text = _netlist(
        '(comp (ref "U1") (value "X"))',
        """
        (net (name "GND") (node (ref "U1") (pin "1")))
        (net (name "GND") (node (ref "U1") (pin "2")))
        """,
    )

    document = parse_kicad_netlist(text)

    assert len(document.pins) == 2
    assert _pin(document, "U1", "1").net == "GND"
    assert _pin(document, "U1", "2").net == "GND"


def test_parse_duplicate_pin_across_same_net_blocks_raises() -> None:
    text = _netlist(
        '(comp (ref "U1") (value "X"))',
        """
        (net (name "GND") (node (ref "U1") (pin "1")))
        (net (name "GND") (node (ref "U1") (pin "1")))
        """,
    )

    with pytest.raises(ValueError, match="duplicate pin U1.1"):
        parse_kicad_netlist(text)


def test_parse_duplicate_component_ref_raises() -> None:
    text = _netlist(
        """
        (comp (ref "U1") (value "A"))
        (comp (ref "U1") (value "B"))
        """,
        '(net (name "VIN") (node (ref "U1") (pin "1")))',
    )

    with pytest.raises(ValueError, match="duplicate component ref 'U1'"):
        parse_kicad_netlist(text)


def test_kicad_and_csv_produce_identical_diff() -> None:
    old_net = _netlist(
        '(comp (ref "U1") (value "MFR") (footprint "LQFP-64"))',
        """
        (net (name "SIG") (node (ref "U1") (pin "1")))
        (net (name "GND") (node (ref "U1") (pin "2")))
        """,
    )
    new_net = _netlist(
        '(comp (ref "U1") (value "MFR") (footprint "LQFP-64"))',
        """
        (net (name "VIN") (node (ref "U1") (pin "1")))
        (net (name "GND") (node (ref "U1") (pin "2")))
        """,
    )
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
