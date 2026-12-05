"""File-level adapter for the netlist diff plugin.

Reading files is confined to this module; the CSV/KiCad parsers and diff rules
stay pure so the same logic can later be exposed through an MCP tool or
endpoint. The input format is detected from the file suffix or supplied
explicitly.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from services.rd_gate.domain.netlist_diff import (
    NetlistDiffResult,
    NetlistDocument,
    diff_netlists,
)
from services.rd_gate.plugins.netlist_diff.csv import parse_netlist_csv
from services.rd_gate.plugins.netlist_diff.kicad import parse_kicad_netlist

NetlistFormat = Literal["csv", "kicad"]

_FORMAT_BY_SUFFIX: dict[str, NetlistFormat] = {
    ".csv": "csv",
    ".net": "kicad",
    ".kicad_net": "kicad",
}


def detect_netlist_format(path: str | Path) -> NetlistFormat:
    """Detect the netlist format from a file suffix or raise a clear error."""
    file_path = Path(path)
    suffix = file_path.suffix.lower()
    fmt = _FORMAT_BY_SUFFIX.get(suffix)
    if fmt is None:
        raise ValueError(
            f"cannot detect netlist format for {file_path.name!r} "
            f"(suffix {suffix!r}); specify --input-format csv or kicad"
        )
    return fmt


def _load_document(
    path: str | Path,
    input_format: NetlistFormat | None,
) -> NetlistDocument:
    text = Path(path).read_text(encoding="utf-8-sig")
    resolved = input_format if input_format is not None else detect_netlist_format(path)
    if resolved == "kicad":
        return parse_kicad_netlist(text)
    return parse_netlist_csv(text)


def diff_netlist_files(
    old_path: str | Path,
    new_path: str | Path,
    input_format: NetlistFormat | None = None,
) -> NetlistDiffResult:
    """Read two netlists and return the deterministic diff between them.

    ``input_format`` overrides suffix-based detection for both files; when
    omitted each file is detected independently from its own suffix.
    """
    old_document = _load_document(old_path, input_format)
    new_document = _load_document(new_path, input_format)
    return diff_netlists(old_document, new_document)
