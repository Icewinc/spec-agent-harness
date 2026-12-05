"""Deterministic text-netlist diff rules.

Two revisions of a normalised CSV netlist are compared pin by pin. Every rule
in this module is pure: no model, no network, no file or environment access.
The caller parses CSV and reads files in the plugin/CLI layer, then passes the
resulting :class:`NetlistDocument` values here.

Findings are sorted by severity rank (hard, warn, info), rule id, refdes, pin
and the old/new values so repeated runs on the same inputs produce identical
output.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field, model_validator

NetClass = Literal["power", "ground", "signal"]
Severity = Literal["hard", "warn", "info"]

_SEVERITY_RANK: dict[Severity, int] = {"hard": 0, "warn": 1, "info": 2}

_GROUND_NET_NAMES = frozenset(
    {"GND", "AGND", "DGND", "GNDA", "GNDD", "GNDP", "VSS", "0V", "EARTH"}
)
_POWER_NET_NAMES = frozenset(
    {"VIN", "VOUT", "VBUS", "VDD", "VCC", "VBAT", "VEE", "VPP", "VREF"}
)
_POWER_NET_PREFIXES = ("VDD", "VCC", "AVDD", "DVDD")
_POWER_RAIL_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?V\d*$")
_UNCONNECTED_NETS = frozenset({"", "NC"})


class NetlistPin(BaseModel):
    """One row of a normalised netlist: a device pin bound to a net."""

    refdes: str = Field(min_length=1)
    pin: str = Field(min_length=1)
    net: str = ""
    part_number: str = ""
    package: str = ""
    net_class: NetClass | None = None
    voltage: float | None = None


class NetlistDocument(BaseModel):
    """A complete netlist revision; pins are unique by ``(refdes, pin)``."""

    pins: list[NetlistPin] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_pins(self) -> NetlistDocument:
        seen: set[tuple[str, str]] = set()
        for pin in self.pins:
            key = (pin.refdes, pin.pin)
            if key in seen:
                raise ValueError(f"duplicate pin {pin.refdes}.{pin.pin}")
            seen.add(key)
        return self

    def pin_index(self) -> dict[tuple[str, str], NetlistPin]:
        """Return a mapping from ``(refdes, pin)`` to the pin record."""
        return {(pin.refdes, pin.pin): pin for pin in self.pins}

    def find_pin(self, refdes: str, pin: str) -> NetlistPin | None:
        """Look up a single pin, returning ``None`` when it is absent."""
        for candidate in self.pins:
            if candidate.refdes == refdes and candidate.pin == pin:
                return candidate
        return None


class NetlistFinding(BaseModel):
    """One deterministic difference finding between two netlist revisions."""

    rule_id: str = Field(min_length=1)
    severity: Severity
    message: str = Field(min_length=1)
    refdes: str
    pin: str
    old_value: str | None = None
    new_value: str | None = None


class NetlistDiffResult(BaseModel):
    """Findings plus counts, ready for JSON or Markdown rendering."""

    findings: list[NetlistFinding] = Field(default_factory=list)
    summary: dict[str, int] = Field(default_factory=dict)


def infer_net_class(net: str) -> NetClass:
    """Infer ``power``/``ground``/``signal`` from a net name.

    Explicit CSV ``net_class`` values always win; this fallback only applies
    when the column is empty. The rules are deliberately conservative.
    """
    token = net.strip().upper()
    if token.startswith("+"):
        return "power"
    if token in _GROUND_NET_NAMES or token.startswith(("GND", "AGND", "DGND", "VSS")):
        return "ground"
    if (
        token in _POWER_NET_NAMES
        or token.startswith(_POWER_NET_PREFIXES)
        or _POWER_RAIL_RE.match(token)
    ):
        return "power"
    return "signal"


def effective_net_class(pin: NetlistPin) -> NetClass:
    """Return the explicit net class or the name-inferred fallback."""
    if pin.net_class is not None:
        return pin.net_class
    return infer_net_class(pin.net)


def is_unconnected(net: str) -> bool:
    """Return True for empty and ``NC`` nets."""
    return net.strip().upper() in _UNCONNECTED_NETS


def _pin_key(pin: NetlistPin) -> tuple[str, str]:
    return (pin.refdes, pin.pin)


@dataclass(frozen=True)
class _Component:
    """Deterministic component-level metadata for one refdes."""

    refdes: str
    pin: str
    part_number: str
    package: str


def _component_map(document: NetlistDocument) -> dict[str, _Component]:
    """Collapse a document to one metadata record per refdes.

    The representative pin is the first pin in ``(refdes, pin)`` order. When
    only some rows carry ``part_number``/``package``, the first non-empty value
    in that same order is used. Conflicting non-empty metadata is resolved by
    that deterministic first-value rule rather than being guessed.
    """
    grouped: dict[str, list[NetlistPin]] = {}
    for pin in sorted(document.pins, key=_pin_key):
        grouped.setdefault(pin.refdes, []).append(pin)
    components: dict[str, _Component] = {}
    for refdes, pins in grouped.items():
        components[refdes] = _Component(
            refdes=refdes,
            pin=pins[0].pin,
            part_number=next((pin.part_number for pin in pins if pin.part_number), ""),
            package=next((pin.package for pin in pins if pin.package), ""),
        )
    return components


def _power_net_voltages(
    document: NetlistDocument,
) -> dict[str, tuple[float | None, str, str]]:
    """Map each power net name to its declared voltage and a source pin.

    Nets with no declared voltage are still included with ``None`` so a
    transition between "declared" and "undeclared" is not silently dropped.
    The source is the first by ``(refdes, pin)`` that declares a voltage, or
    the first power pin when no row declares one.
    """
    grouped: dict[str, list[NetlistPin]] = {}
    for pin in sorted(document.pins, key=_pin_key):
        net = pin.net.strip()
        if not net or effective_net_class(pin) != "power":
            continue
        grouped.setdefault(net, []).append(pin)
    voltages: dict[str, tuple[float | None, str, str]] = {}
    for net, pins in grouped.items():
        source = next((pin for pin in pins if pin.voltage is not None), pins[0])
        voltages[net] = (source.voltage, source.refdes, source.pin)
    return voltages


def _format_float(value: float) -> str:
    return f"{value:g}"


def _finding(
    rule_id: str,
    severity: Severity,
    message: str,
    refdes: str,
    pin: str,
    old_value: str | None = None,
    new_value: str | None = None,
) -> NetlistFinding:
    return NetlistFinding(
        rule_id=rule_id,
        severity=severity,
        message=message,
        refdes=refdes,
        pin=pin,
        old_value=old_value,
        new_value=new_value,
    )


def _power_rail_message(
    old_pin: NetlistPin,
    new_pin: NetlistPin,
    old_class: NetClass,
    new_class: NetClass,
) -> str:
    prefix = f"{old_pin.refdes}.{old_pin.pin} moved"
    if old_class == "power" and new_class == "power":
        return f"{prefix} between power nets from {old_pin.net!r} to {new_pin.net!r}"
    if old_class == "power" and new_class == "ground":
        return f"{prefix} from power net {old_pin.net!r} to ground net {new_pin.net!r}"
    if old_class == "power" and new_class == "signal":
        return f"{prefix} from power net {old_pin.net!r} to signal net {new_pin.net!r}"
    return (
        f"{prefix} from {old_class} net {old_pin.net!r} "
        f"to {new_class} net {new_pin.net!r}"
    )


def _net_changes(
    old_pins: dict[tuple[str, str], NetlistPin],
    new_pins: dict[tuple[str, str], NetlistPin],
) -> list[NetlistFinding]:
    findings: list[NetlistFinding] = []
    for key in sorted(old_pins.keys() & new_pins.keys()):
        old_pin = old_pins[key]
        new_pin = new_pins[key]
        if old_pin.net.strip() == new_pin.net.strip():
            continue
        if is_unconnected(new_pin.net):
            # Reported by the unconnected-pin rule instead of a net change.
            continue
        old_class = effective_net_class(old_pin)
        new_class = effective_net_class(new_pin)
        if old_class == "power" or new_class == "power":
            findings.append(
                _finding(
                    "netlist.power_rail_reassigned",
                    "hard",
                    _power_rail_message(old_pin, new_pin, old_class, new_class),
                    old_pin.refdes,
                    old_pin.pin,
                    old_pin.net,
                    new_pin.net,
                )
            )
            continue
        findings.append(
            _finding(
                "netlist.pin_net_changed",
                "info",
                f"{old_pin.refdes}.{old_pin.pin} net changed from "
                f"{old_pin.net!r} to {new_pin.net!r}",
                old_pin.refdes,
                old_pin.pin,
                old_pin.net,
                new_pin.net,
            )
        )
    return findings


def _voltage_changes(
    old_document: NetlistDocument,
    new_document: NetlistDocument,
) -> list[NetlistFinding]:
    findings: list[NetlistFinding] = []
    old_voltages = _power_net_voltages(old_document)
    new_voltages = _power_net_voltages(new_document)
    for net in sorted(old_voltages.keys() & new_voltages.keys()):
        old_value, old_refdes, old_pin = old_voltages[net]
        new_value, new_refdes, new_pin = new_voltages[net]
        if old_value == new_value:
            continue
        refdes = min(old_refdes, new_refdes)
        pin = old_pin if refdes == old_refdes else new_pin
        if old_value is None:
            assert new_value is not None
            message = (
                f"Power net {net!r} gained a declared voltage of "
                f"{_format_float(new_value)} V; the old netlist had none"
            )
        elif new_value is None:
            message = (
                f"Power net {net!r} lost its declared voltage of "
                f"{_format_float(old_value)} V"
            )
        else:
            message = (
                f"Power net {net!r} voltage changed from "
                f"{_format_float(old_value)} V to {_format_float(new_value)} V"
            )
        findings.append(
            _finding(
                "netlist.power_rail_voltage_changed",
                "hard",
                message,
                refdes,
                pin,
                None if old_value is None else _format_float(old_value),
                None if new_value is None else _format_float(new_value),
            )
        )
    return findings


def _unconnected_pins(
    old_pins: dict[tuple[str, str], NetlistPin],
    new_pins: dict[tuple[str, str], NetlistPin],
) -> list[NetlistFinding]:
    findings: list[NetlistFinding] = []
    for key in sorted(old_pins.keys() & new_pins.keys()):
        old_pin = old_pins[key]
        new_pin = new_pins[key]
        if is_unconnected(old_pin.net) or not is_unconnected(new_pin.net):
            continue
        findings.append(
            _finding(
                "netlist.pin_became_unconnected",
                "hard",
                f"{old_pin.refdes}.{old_pin.pin} was connected to "
                f"{old_pin.net!r} and is now unconnected",
                old_pin.refdes,
                old_pin.pin,
                old_pin.net,
                new_pin.net,
            )
        )
    for key in sorted(new_pins.keys() - old_pins.keys()):
        new_pin = new_pins[key]
        if not is_unconnected(new_pin.net):
            continue
        findings.append(
            _finding(
                "netlist.unconnected_pin",
                "warn",
                f"{new_pin.refdes}.{new_pin.pin} is unconnected in the new "
                f"netlist ({new_pin.part_number or 'unknown part'})",
                new_pin.refdes,
                new_pin.pin,
                None,
                new_pin.net,
            )
        )
    return findings


def _package_changes(
    old_components: dict[str, _Component],
    new_components: dict[str, _Component],
) -> list[NetlistFinding]:
    findings: list[NetlistFinding] = []
    for refdes in sorted(old_components.keys() & new_components.keys()):
        old_pin = old_components[refdes]
        new_pin = new_components[refdes]
        if old_pin.package == new_pin.package:
            if old_pin.part_number != new_pin.part_number:
                findings.append(
                    _finding(
                        "netlist.part_number_changed",
                        "info",
                        f"{refdes} part number changed from "
                        f"{old_pin.part_number!r} to {new_pin.part_number!r}",
                        refdes,
                        new_pin.pin,
                        old_pin.part_number,
                        new_pin.part_number,
                    )
                )
            continue
        part_changed = old_pin.part_number != new_pin.part_number
        findings.append(
            _finding(
                "netlist.package_incompatible"
                if part_changed
                else "netlist.package_changed",
                "hard" if part_changed else "warn",
                (
                    f"{refdes} package changed to {new_pin.package!r} while "
                    f"part number changed from {old_pin.part_number!r} to "
                    f"{new_pin.part_number!r}"
                    if part_changed
                    else f"{refdes} package changed from {old_pin.package!r} "
                    f"to {new_pin.package!r} with the same part number"
                ),
                refdes,
                new_pin.pin,
                old_pin.package,
                new_pin.package,
            )
        )
    return findings


def _info_changes(
    old_document: NetlistDocument,
    new_document: NetlistDocument,
    old_pins: dict[tuple[str, str], NetlistPin],
    new_pins: dict[tuple[str, str], NetlistPin],
) -> list[NetlistFinding]:
    findings: list[NetlistFinding] = []
    old_components = _component_map(old_document)
    new_components = _component_map(new_document)
    old_refdes = set(old_components)
    new_refdes = set(new_components)

    for refdes in sorted(new_refdes - old_refdes):
        pin = new_components[refdes]
        findings.append(
            _finding(
                "netlist.component_added",
                "info",
                f"Component {refdes} ({pin.part_number or 'unknown part'}) "
                f"added in package {pin.package or 'unspecified'}",
                refdes,
                pin.pin,
                None,
                pin.part_number,
            )
        )
    for refdes in sorted(old_refdes - new_refdes):
        pin = old_components[refdes]
        findings.append(
            _finding(
                "netlist.component_removed",
                "info",
                f"Component {refdes} ({pin.part_number or 'unknown part'}) "
                f"removed from the new netlist",
                refdes,
                pin.pin,
                pin.part_number,
                None,
            )
        )

    for refdes in sorted(old_refdes & new_refdes):
        old_ref_pins = {
            key[1]: pin for key, pin in old_pins.items() if key[0] == refdes
        }
        new_ref_pins = {
            key[1]: pin for key, pin in new_pins.items() if key[0] == refdes
        }
        for pin_name in sorted(new_ref_pins.keys() - old_ref_pins.keys()):
            new_pin = new_ref_pins[pin_name]
            if is_unconnected(new_pin.net):
                # Already reported by the unconnected-pin warn rule.
                continue
            findings.append(
                _finding(
                    "netlist.pin_added",
                    "info",
                    f"{refdes}.{pin_name} added on net {new_pin.net!r}",
                    refdes,
                    pin_name,
                    None,
                    new_pin.net,
                )
            )
        for pin_name in sorted(old_ref_pins.keys() - new_ref_pins.keys()):
            old_pin = old_ref_pins[pin_name]
            findings.append(
                _finding(
                    "netlist.pin_removed",
                    "info",
                    f"{refdes}.{pin_name} removed; it was on net {old_pin.net!r}",
                    refdes,
                    pin_name,
                    old_pin.net,
                    None,
                )
            )
    return findings


def _sort_key(finding: NetlistFinding) -> tuple[int, str, str, str, str, str]:
    return (
        _SEVERITY_RANK[finding.severity],
        finding.rule_id,
        finding.refdes,
        finding.pin,
        finding.old_value or "",
        finding.new_value or "",
    )


def _summarise(findings: list[NetlistFinding]) -> dict[str, int]:
    summary = {"total": len(findings), "hard": 0, "warn": 0, "info": 0}
    for finding in findings:
        summary[finding.severity] += 1
    return summary


def diff_netlists(
    old: NetlistDocument,
    new: NetlistDocument,
) -> NetlistDiffResult:
    """Diff two netlist revisions with the deterministic rule set."""
    old_pins = old.pin_index()
    new_pins = new.pin_index()

    findings: list[NetlistFinding] = []
    findings.extend(_net_changes(old_pins, new_pins))
    findings.extend(_voltage_changes(old, new))
    findings.extend(_unconnected_pins(old_pins, new_pins))
    findings.extend(_package_changes(_component_map(old), _component_map(new)))
    findings.extend(_info_changes(old, new, old_pins, new_pins))
    findings.sort(key=_sort_key)

    return NetlistDiffResult(findings=findings, summary=_summarise(findings))
