"""Diff two standardised CSV netlists without invoking any model or network.

Usage:
    uv run python scripts/netlist_diff.py old.csv new.csv [--format json|markdown]

A difference is data, not a script failure, so a successful diff exits 0 even
when hard findings are present. Malformed input or unreadable files exit 2.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from services.rd_gate.domain.netlist_diff import NetlistDiffResult
from services.rd_gate.plugins.netlist_diff.service import diff_netlist_files


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Deterministic diff of two normalised CSV netlists.",
    )
    parser.add_argument("old", type=Path, help="Baseline CSV netlist path.")
    parser.add_argument("new", type=Path, help="Updated CSV netlist path.")
    parser.add_argument(
        "--format",
        choices=("json", "markdown"),
        default="json",
        help="Output format (default: json).",
    )
    return parser.parse_args(argv)


def _render_json(result: NetlistDiffResult) -> str:
    return json.dumps(result.model_dump(mode="json"), ensure_ascii=False, indent=2)


def _md_cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")


def _render_markdown(result: NetlistDiffResult) -> str:
    lines = [
        "# Netlist diff",
        "",
        "| Severity | Rule | Refdes | Pin | Old | New |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for finding in result.findings:
        old_value = finding.old_value if finding.old_value is not None else "-"
        new_value = finding.new_value if finding.new_value is not None else "-"
        cells = (
            finding.severity,
            finding.rule_id,
            finding.refdes,
            finding.pin,
            old_value,
            new_value,
        )
        lines.append("| " + " | ".join(_md_cell(cell) for cell in cells) + " |")
    summary = result.summary
    lines.extend(
        [
            "",
            (
                f"Total: {summary.get('total', 0)} "
                f"(hard {summary.get('hard', 0)}, "
                f"warn {summary.get('warn', 0)}, "
                f"info {summary.get('info', 0)})"
            ),
        ]
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """Run the CLI and print findings; errors exit non-zero."""
    args = _parse_args(argv)
    try:
        result = diff_netlist_files(args.old, args.new)
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if args.format == "markdown":
        print(_render_markdown(result))
    else:
        print(_render_json(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
