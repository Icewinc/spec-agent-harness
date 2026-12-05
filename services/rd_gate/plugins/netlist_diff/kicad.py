"""Parse real KiCad 6/7 ``.net`` exports into pure netlist documents.

KiCad exports a single S-expression rooted at ``(export (version "E") ...)``
(``"D"`` is accepted for older files). Only ``components`` (``comp``) and
``nets`` (``net``/``node``) are used; ``libparts``, ``libraries``, ``design``
and other sections are ignored.

The adapter also normalises KiCad-specific details before the pure diff rules
see the document:

* ``unconnected-(J1-Pad2)`` nets become ``NC`` so the unconnected-pin rules
  fire.
* Hierarchical names keep their full text as identity, while ``net_class`` is
  inferred from the final path segment (``/Power/3V3`` -> ``power``).

The parser accepts a string and never touches the filesystem.
"""

from __future__ import annotations

import re
from typing import TypeAlias

from services.rd_gate.domain.netlist_diff import (
    NetClass,
    NetlistDocument,
    NetlistPin,
    infer_net_class,
)

SExpr: TypeAlias = str | list["SExpr"]

_WHITESPACE = " \t\r\n"
_ESCAPE_CHARS = {
    '"': '"',
    "\\": "\\",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "b": "\b",
    "f": "\f",
}
_PART_NUMBER_PROPERTIES = frozenset(
    {
        "PN",
        "MPN",
        "PARTNO",
        "PART_NO",
        "PART_NUMBER",
        "MANUFACTURER_PART_NUMBER",
    }
)
_SUPPORTED_VERSIONS = frozenset({"D", "E"})
_UNCONNECTED_NET_RE = re.compile(r"^unconnected-\(.*\)$", re.IGNORECASE)


class _SExprParser:
    """Minimal S-expression reader for KiCad netlists."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0

    def parse_all(self) -> list[SExpr]:
        expressions: list[SExpr] = []
        self._skip_whitespace()
        while self.pos < len(self.text):
            expressions.append(self._parse_expression())
            self._skip_whitespace()
        return expressions

    def _skip_whitespace(self) -> None:
        while self.pos < len(self.text) and self.text[self.pos] in _WHITESPACE:
            self.pos += 1

    def _parse_expression(self) -> SExpr:
        char = self.text[self.pos]
        if char == "(":
            return self._parse_list()
        if char == ")":
            raise ValueError("unexpected ')' outside of a list")
        if char == '"':
            return self._parse_quoted_string()
        return self._parse_atom()

    def _parse_list(self) -> list[SExpr]:
        self.pos += 1
        items: list[SExpr] = []
        while True:
            self._skip_whitespace()
            if self.pos >= len(self.text):
                raise ValueError("unbalanced parentheses: missing closing ')'")
            if self.text[self.pos] == ")":
                self.pos += 1
                return items
            items.append(self._parse_expression())

    def _parse_quoted_string(self) -> str:
        self.pos += 1
        chars: list[str] = []
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char == '"':
                self.pos += 1
                return "".join(chars)
            if char == "\\":
                self.pos += 1
                if self.pos >= len(self.text):
                    raise ValueError("unterminated escape sequence in string")
                escaped = self.text[self.pos]
                chars.append(_ESCAPE_CHARS.get(escaped, escaped))
                self.pos += 1
                continue
            chars.append(char)
            self.pos += 1
        raise ValueError("unterminated quoted string")

    def _parse_atom(self) -> str:
        start = self.pos
        while (
            self.pos < len(self.text)
            and self.text[self.pos] not in _WHITESPACE
            and self.text[self.pos] not in '()"'
        ):
            self.pos += 1
        return self.text[start : self.pos]


def _tag(expression: SExpr) -> str | None:
    if isinstance(expression, list) and expression and isinstance(expression[0], str):
        return expression[0]
    return None


def _children(expression: SExpr, tag: str) -> list[list[SExpr]]:
    if not isinstance(expression, list):
        return []
    return [
        child
        for child in expression[1:]
        if isinstance(child, list) and child and child[0] == tag
    ]


def _find_section(root: list[SExpr], tag: str) -> list[SExpr]:
    for child in root[1:]:
        if isinstance(child, list) and child and child[0] == tag:
            return child
    raise ValueError(f"missing {tag!r} section")


def _child_text(expression: list[SExpr], tag: str) -> str | None:
    for child in expression[1:]:
        if isinstance(child, list) and child and child[0] == tag:
            if len(child) < 2 or not isinstance(child[1], str):
                return None
            return child[1]
    return None


def _first_bare_string(expression: list[SExpr]) -> str | None:
    for child in expression[1:]:
        if isinstance(child, str):
            return child
    return None


def _required_text(expression: list[SExpr], tag: str, context: str) -> str:
    value = _child_text(expression, tag)
    if value is None or not value.strip():
        raise ValueError(f"{context}: missing {tag}")
    return value.strip()


def _normalise_key(raw: str) -> str:
    return raw.strip().upper().replace(" ", "_").replace("-", "_")


def _property_value(prop: list[SExpr]) -> tuple[str | None, str | None]:
    """Read both ``(property "PN" "x")`` and ``(property (name "PN") (value "x"))``."""
    if len(prop) >= 3 and isinstance(prop[1], str) and isinstance(prop[2], str):
        return prop[1], prop[2]
    return _child_text(prop, "name"), _child_text(prop, "value")


def _clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _fields_part_number(comp: list[SExpr]) -> str | None:
    for fields in _children(comp, "fields"):
        for field in _children(fields, "field"):
            name = _clean_text(_child_text(field, "name"))
            if name is None or _normalise_key(name) not in _PART_NUMBER_PROPERTIES:
                continue
            value = _clean_text(
                _child_text(field, "value") or _first_bare_string(field)
            )
            if value is not None:
                return value
    return None


def _part_number(comp: list[SExpr]) -> str:
    for child in _children(comp, "pn"):
        if len(child) >= 2 and isinstance(child[1], str):
            value = _clean_text(child[1])
            if value is not None:
                return value
    for prop in _children(comp, "property"):
        name, raw_value = _property_value(prop)
        value = _clean_text(raw_value)
        if (
            name is not None
            and value is not None
            and _normalise_key(name) in _PART_NUMBER_PROPERTIES
        ):
            return value
    fields_value = _fields_part_number(comp)
    if fields_value is not None:
        return fields_value
    return _clean_text(_child_text(comp, "value")) or ""


def _find_root(expressions: list[SExpr]) -> list[SExpr]:
    for expression in expressions:
        if _tag(expression) != "export":
            continue
        assert isinstance(expression, list)
        version = _child_text(expression, "version")
        if version is None:
            raise ValueError("KiCad netlist export is missing a (version ...) element")
        normalised = version.strip().upper()
        if normalised not in _SUPPORTED_VERSIONS:
            raise ValueError(
                f"unsupported KiCad netlist version {version!r}; expected 'E' or 'D'"
            )
        return expression
    raise ValueError('not a KiCad netlist: expected an (export (version "E") ...) root')


def _last_net_segment(name: str) -> str:
    segments = [segment for segment in name.split("/") if segment]
    return segments[-1] if segments else name


def _normalise_net(name: str) -> tuple[str, NetClass]:
    """Map a KiCad net name to the diff identity and an explicit net class."""
    stripped = name.strip()
    if _UNCONNECTED_NET_RE.match(stripped):
        return "NC", "signal"
    return stripped, infer_net_class(_last_net_segment(stripped))


def parse_kicad_netlist(text: str) -> NetlistDocument:
    """Parse a real KiCad 6/7 ``.net`` export into a netlist document."""
    expressions = _SExprParser(text).parse_all()
    if not expressions:
        raise ValueError("KiCad netlist is empty")
    root = _find_root(expressions)

    components: dict[str, tuple[str, str]] = {}
    for index, comp in enumerate(
        _children(_find_section(root, "components"), "comp"), 1
    ):
        context = f"component #{index}"
        refdes = _required_text(comp, "ref", context)
        if refdes in components:
            raise ValueError(f"{context}: duplicate component ref {refdes!r}")
        package = _child_text(comp, "footprint") or ""
        components[refdes] = (_part_number(comp), package)

    pins: list[NetlistPin] = []
    seen: set[tuple[str, str]] = set()
    for index, net in enumerate(_children(_find_section(root, "nets"), "net"), 1):
        net_context = f"net #{index}"
        name = _required_text(net, "name", net_context)
        net_value, net_class = _normalise_net(name)
        for node in _children(net, "node"):
            refdes = _required_text(node, "ref", f"{net_context} node")
            pin = _required_text(node, "pin", f"{net_context} node")
            if refdes not in components:
                raise ValueError(
                    f"{net_context} node {refdes}.{pin}: ref {refdes!r} "
                    "is not defined in components"
                )
            key = (refdes, pin)
            if key in seen:
                raise ValueError(f"{net_context}: duplicate pin {refdes}.{pin}")
            seen.add(key)
            part_number, package = components[refdes]
            pins.append(
                NetlistPin(
                    refdes=refdes,
                    pin=pin,
                    net=net_value,
                    part_number=part_number,
                    package=package,
                    net_class=net_class,
                )
            )

    return NetlistDocument(pins=pins)
