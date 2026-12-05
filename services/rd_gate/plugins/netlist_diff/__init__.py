"""Deterministic text-netlist diff plugin (CSV edition)."""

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
from services.rd_gate.plugins.netlist_diff.service import diff_netlist_files

__all__ = [
    "NetlistDiffResult",
    "NetlistDocument",
    "NetlistFinding",
    "NetlistPin",
    "diff_netlist_files",
    "diff_netlists",
    "effective_net_class",
    "infer_net_class",
    "is_unconnected",
    "parse_netlist_csv",
]
