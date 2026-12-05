"""Parse KiCad 6/7 ``.net`` S-expression netlists into pure documents.

The parser is a small, dependency-free S-expression reader. It accepts a
string and never touches the filesystem: the service and CLI layers own file
IO. Only ``components`` (``comp``) and ``nets`` (``node``) sections are used;
``libparts``, ``libraries``, ``design`` and other KiCad sections are ignored.
"""

from __future__ import annotations

from typing import TypeAlias

from services.rd_gate.domain.netlist_diff import NetlistDocument, NetlistPin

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


def _required_text(expression: list[SExpr], tag: str, context: str) -> str:
    value = _child_text(expression, tag)
    if value is None or not value.strip():
        raise ValueError(f"{context}: missing {tag}")
    return value.strip()


def _property_part_number(comp: list[SExpr]) -> str | None:
    for child in comp[1:]:
        if not isinstance(child, list) or not child:
            continue
        if child[0] == "pn" and len(child) >= 2 and isinstance(child[1], str):
            return child[1]
        if (
            child[0] == "property"
            and len(child) >= 3
            and isinstance(child[1], str)
            and isinstance(child[2], str)
        ):
            key = child[1].strip().upper().replace(" ", "_").replace("-", "_")
            if key in _PART_NUMBER_PROPERTIES:
                return child[2]
    return None


def _find_root(expressions: list[SExpr]) -> list[SExpr]:
    for expression in expressions:
        if _tag(expression) == "kicad_netlist":
            assert isinstance(expression, list)
            return expression
    raise ValueError("not a KiCad netlist: expected a (kicad_netlist ...) root")


def parse_kicad_netlist(text: str) -> NetlistDocument:
    """Parse a KiCad 6/7 ``.net`` S-expression string into a netlist document."""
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
        part_number = _property_part_number(comp)
        if part_number is None:
            part_number = _child_text(comp, "value") or ""
        package = _child_text(comp, "footprint") or ""
        components[refdes] = (part_number, package)

    pins: list[NetlistPin] = []
    seen: set[tuple[str, str]] = set()
    for index, net in enumerate(_children(_find_section(root, "nets"), "net"), 1):
        net_context = f"net #{index}"
        name = _required_text(net, "name", net_context)
        for node in _children(net, "node"):
            refdes = _required_text(node, "ref", f"{net_context} node")
            pin = _required_text(node, "pin", f"{net_context} node")
            key = (refdes, pin)
            if key in seen:
                raise ValueError(f"{net_context}: duplicate pin {refdes}.{pin}")
            seen.add(key)
            part_number, package = components.get(refdes, ("", ""))
            pins.append(
                NetlistPin(
                    refdes=refdes,
                    pin=pin,
                    net=name,
                    part_number=part_number,
                    package=package,
                )
            )

    return NetlistDocument(pins=pins)
