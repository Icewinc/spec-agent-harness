"""Parse a normalised netlist CSV export into a pure document value.

The parser accepts a string and never touches the filesystem; the service and
CLI layers own file IO. Header names are case-insensitive and surrounding
whitespace is ignored. Malformed input raises ``ValueError`` instead of being
skipped silently.
"""

from __future__ import annotations

import csv
import io
from typing import get_args

from services.rd_gate.domain.netlist_diff import NetClass, NetlistDocument, NetlistPin

REQUIRED_COLUMNS: tuple[str, ...] = (
    "refdes",
    "pin",
    "net",
    "part_number",
    "package",
    "net_class",
    "voltage",
)
_NET_CLASSES = frozenset(get_args(NetClass))


def _split_header(text: str) -> tuple[list[str], list[list[str]], list[int]]:
    reader = csv.reader(io.StringIO(text))
    rows: list[list[str]] = []
    line_numbers: list[int] = []
    for line_number, row in enumerate(reader, start=1):
        if line_number == 1:
            rows.append(row)
            line_numbers.append(line_number)
            continue
        if not row or all(cell.strip() == "" for cell in row):
            continue
        rows.append(row)
        line_numbers.append(line_number)
    if not rows:
        raise ValueError("netlist CSV is empty")
    return rows[0], rows[1:], line_numbers[1:]


def _column_map(header: list[str]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for index, raw_name in enumerate(header):
        name = raw_name.lstrip("﻿").strip().lower()
        if not name:
            continue
        if name in mapping:
            raise ValueError(f"duplicate CSV column {name!r}")
        mapping[name] = index
    missing = [column for column in REQUIRED_COLUMNS if column not in mapping]
    if missing:
        raise ValueError(
            "netlist CSV is missing required column(s): " + ", ".join(missing)
        )
    return mapping


def _row_record(row: list[str], mapping: dict[str, int], width: int) -> dict[str, str]:
    if len(row) > width:
        raise ValueError(f"row has {len(row)} columns but header has {width}")
    padded = row + [""] * (width - len(row))
    return {name: padded[index].strip() for name, index in mapping.items()}


def parse_netlist_csv(text: str) -> NetlistDocument:
    """Parse a standardised netlist CSV string into a :class:`NetlistDocument`."""
    header, rows, line_numbers = _split_header(text)
    mapping = _column_map(header)
    width = len(header)

    pins: list[NetlistPin] = []
    seen: set[tuple[str, str]] = set()
    for row, line_number in zip(rows, line_numbers, strict=True):
        record = _row_record(row, mapping, width)
        refdes = record["refdes"]
        pin_name = record["pin"]
        if not refdes:
            raise ValueError(f"line {line_number}: refdes must not be empty")
        if not pin_name:
            raise ValueError(f"line {line_number}: pin must not be empty")
        key = (refdes, pin_name)
        if key in seen:
            raise ValueError(f"line {line_number}: duplicate pin {refdes}.{pin_name}")
        seen.add(key)

        raw_class = record["net_class"].lower()
        if raw_class and raw_class not in _NET_CLASSES:
            raise ValueError(
                f"line {line_number}: invalid net_class {record['net_class']!r}; "
                "expected one of power, ground, signal"
            )

        raw_voltage = record["voltage"]
        voltage: float | None = None
        if raw_voltage:
            try:
                voltage = float(raw_voltage)
            except ValueError:
                raise ValueError(
                    f"line {line_number}: invalid voltage {raw_voltage!r}"
                ) from None

        pins.append(
            NetlistPin(
                refdes=refdes,
                pin=pin_name,
                net=record["net"],
                part_number=record["part_number"],
                package=record["package"],
                net_class=raw_class or None,
                voltage=voltage,
            )
        )

    return NetlistDocument(pins=pins)
