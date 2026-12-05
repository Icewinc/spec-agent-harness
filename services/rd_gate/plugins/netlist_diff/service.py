"""File-level adapter for the netlist diff plugin.

Reading files is confined to this module; the CSV parser and diff rules stay
pure so the same logic can later be exposed through an MCP tool or endpoint.
"""

from __future__ import annotations

from pathlib import Path

from services.rd_gate.domain.netlist_diff import NetlistDiffResult, diff_netlists
from services.rd_gate.plugins.netlist_diff.csv import parse_netlist_csv


def diff_netlist_files(
    old_path: str | Path,
    new_path: str | Path,
) -> NetlistDiffResult:
    """Read two CSV netlists and return the deterministic diff between them."""
    old_text = Path(old_path).read_text(encoding="utf-8-sig")
    new_text = Path(new_path).read_text(encoding="utf-8-sig")
    return diff_netlists(
        parse_netlist_csv(old_text),
        parse_netlist_csv(new_text),
    )
