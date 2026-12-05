"""Integration tests for the netlist diff CLI and its example fixtures."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI = REPO_ROOT / "scripts" / "netlist_diff.py"
EXAMPLES = REPO_ROOT / "examples" / "netlist-diff"
EXPECTED = EXAMPLES / "expected_findings.json"
EXPECTED_NET = EXAMPLES / "expected_findings_net.json"

FindingKey = tuple[str, str, str, str]


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def _projection(findings: list[dict[str, object]]) -> list[FindingKey]:
    return [
        (
            str(finding["rule_id"]),
            str(finding["severity"]),
            str(finding["refdes"]),
            str(finding["pin"]),
        )
        for finding in findings
    ]


def test_example_cli_matches_expected_findings() -> None:
    result = _run(
        str(EXAMPLES / "old.csv"),
        str(EXAMPLES / "new.csv"),
        "--format",
        "json",
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    expected = json.loads(EXPECTED.read_text(encoding="utf-8"))
    assert _projection(payload["findings"]) == _projection(expected)
    assert payload["summary"] == {
        "total": 6,
        "hard": 3,
        "warn": 1,
        "info": 2,
    }

    rules = {finding["rule_id"] for finding in payload["findings"]}
    assert {
        "netlist.power_rail_reassigned",
        "netlist.pin_became_unconnected",
        "netlist.package_incompatible",
    } <= rules
    assert "NaN" not in result.stdout
    assert "Infinity" not in result.stdout


def test_kicad_example_cli_matches_expected_findings() -> None:
    result = _run(
        str(EXAMPLES / "old.net"),
        str(EXAMPLES / "new.net"),
        "--format",
        "json",
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    expected = json.loads(EXPECTED_NET.read_text(encoding="utf-8"))
    assert _projection(payload["findings"]) == _projection(expected)
    assert payload["summary"] == {
        "total": 6,
        "hard": 3,
        "warn": 1,
        "info": 2,
    }
    rules = {finding["rule_id"] for finding in payload["findings"]}
    assert {
        "netlist.power_rail_reassigned",
        "netlist.pin_became_unconnected",
        "netlist.package_incompatible",
    } <= rules


def test_kicad_input_override_matches_auto_detection() -> None:
    auto = _run(str(EXAMPLES / "old.net"), str(EXAMPLES / "new.net"))
    explicit = _run(
        str(EXAMPLES / "old.net"),
        str(EXAMPLES / "new.net"),
        "--input-format",
        "kicad",
    )

    assert auto.returncode == 0, auto.stderr
    assert explicit.returncode == 0, explicit.stderr
    assert auto.stdout == explicit.stdout


def test_kicad_malformed_input_exits_nonzero(tmp_path: Path) -> None:
    bad = tmp_path / "bad.net"
    bad.write_text('(export (version "E") (components', encoding="utf-8")

    result = _run(
        str(EXAMPLES / "old.net"),
        str(bad),
        "--format",
        "json",
    )

    assert result.returncode == 2
    assert "unbalanced parentheses" in result.stderr
    assert result.stdout == ""


def test_csv_input_override_on_net_extension(tmp_path: Path) -> None:
    fake = tmp_path / "actually_csv.net"
    fake.write_text(
        "refdes,pin,net,part_number,package,net_class,voltage\n"
        "U1,1,VIN,P,0603,power,\n",
        encoding="utf-8",
    )

    result = _run(str(fake), str(fake), "--input-format", "csv")

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["findings"] == []
    assert "cannot detect netlist format" not in result.stderr


def test_unknown_suffix_requires_explicit_input_format(tmp_path: Path) -> None:
    text = (
        "refdes,pin,net,part_number,package,net_class,voltage\nU1,1,VIN,P,0603,power,\n"
    )
    old = tmp_path / "old.txt"
    new = tmp_path / "new.txt"
    old.write_text(text, encoding="utf-8")
    new.write_text(text, encoding="utf-8")

    auto = _run(str(old), str(new))
    assert auto.returncode == 2
    assert "cannot detect netlist format" in auto.stderr
    assert "specify --input-format" in auto.stderr
    assert "fmt=" not in auto.stderr

    explicit = _run(str(old), str(new), "--input-format", "csv")
    assert explicit.returncode == 0, explicit.stderr
    assert json.loads(explicit.stdout)["findings"] == []


def test_cli_defaults_to_json_and_supports_markdown() -> None:
    json_result = _run(
        str(EXAMPLES / "old.csv"),
        str(EXAMPLES / "new.csv"),
    )
    assert json_result.returncode == 0, json_result.stderr
    payload = json.loads(json_result.stdout)
    assert "findings" in payload and "summary" in payload

    markdown_result = _run(
        str(EXAMPLES / "old.csv"),
        str(EXAMPLES / "new.csv"),
        "--format",
        "markdown",
    )
    assert markdown_result.returncode == 0, markdown_result.stderr
    assert "# Netlist diff" in markdown_result.stdout
    assert "netlist.power_rail_reassigned" in markdown_result.stdout


def test_cli_rejects_malformed_csv_with_nonzero_exit(tmp_path: Path) -> None:
    bad = tmp_path / "bad.csv"
    bad.write_text(
        "refdes,pin,net,part_number,package,net_class\nU1,1,VIN,P,0603,power\n",
        encoding="utf-8",
    )

    result = _run(
        str(EXAMPLES / "old.csv"),
        str(bad),
        "--format",
        "json",
    )

    assert result.returncode == 2
    assert "missing required column" in result.stderr
    assert result.stdout == ""


def test_cli_rejects_missing_file_with_nonzero_exit(tmp_path: Path) -> None:
    result = _run(
        str(tmp_path / "does-not-exist.csv"),
        str(EXAMPLES / "new.csv"),
    )

    assert result.returncode == 2
    assert "Error:" in result.stderr


def test_cli_rejects_non_finite_voltage(tmp_path: Path) -> None:
    bad = tmp_path / "nan.csv"
    bad.write_text(
        "refdes,pin,net,part_number,package,net_class,voltage\n"
        "U1,1,VIN,P,0603,power,nan\n",
        encoding="utf-8",
    )

    result = _run(
        str(EXAMPLES / "old.csv"),
        str(bad),
        "--format",
        "json",
    )

    assert result.returncode == 2
    assert "must be a finite number" in result.stderr
    assert result.stdout == ""


def test_cli_escapes_pipe_characters_in_markdown(tmp_path: Path) -> None:
    header = "refdes,pin,net,part_number,package,net_class,voltage\n"
    old = tmp_path / "old.csv"
    new = tmp_path / "new.csv"
    old.write_text(header + "U1,1,SIG|A,P,0603,signal,\n", encoding="utf-8")
    new.write_text(header + "U1,1,SIG|B,P,0603,signal,\n", encoding="utf-8")

    result = _run(str(old), str(new), "--format", "markdown")

    assert result.returncode == 0, result.stderr
    assert "SIG\\|A" in result.stdout
    assert "SIG\\|B" in result.stdout
