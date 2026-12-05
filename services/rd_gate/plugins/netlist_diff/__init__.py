"""Deterministic text-netlist diff plugin (CSV and KiCad `.net`)."""

from __future__ import annotations

from services.rd_gate.domain.netlist_diff import (
    NetlistDiffResult,
    NetlistDocument,
    NetlistFinding,
    NetlistPin,
    diff_netlists,
    effective_net_class,
    infer_net_class,
    is_unconnected,
)
from services.rd_gate.plugins.netlist_diff.csv import parse_netlist_csv
from services.rd_gate.plugins.netlist_diff.kicad import parse_kicad_netlist
from services.rd_gate.plugins.netlist_diff.service import (
    NetlistFormat,
    detect_netlist_format,
    diff_netlist_files,
)

__all__ = [
    "NetlistDiffResult",
    "NetlistDocument",
    "NetlistFinding",
    "NetlistFormat",
    "NetlistPin",
    "detect_netlist_format",
    "diff_netlist_files",
    "diff_netlists",
    "effective_net_class",
    "infer_net_class",
    "is_unconnected",
    "parse_kicad_netlist",
    "parse_netlist_csv",
]
