import shlex
import sys
from pathlib import Path

from spec_agent_harness.domain.spec import TaskSpec
from spec_agent_harness.gates.runner import (
    GateReport,
    GateResult,
    normalize_error_signature,
    run_gate_command,
    run_gate_commands,
    truncate_output,
)


def _command(code: str) -> str:
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"


def test_truncate_output_keeps_short_text() -> None:
    assert truncate_output("short", limit=100) == "short"


def test_truncate_output_marks_long_text() -> None:
    text = "a" * 200

    truncated = truncate_output(text, limit=50)

    assert "...[truncated]..." in truncated
    assert truncated.startswith("a" * 25)
    assert truncated.endswith("a" * 25)
    assert len(truncated) < len(text)


def test_error_signature_is_stable_across_ansi_and_timing(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    command = "uv run pytest"
    output_a = f"\x1b[31m{repo}/src/a.py:1: error: boom\x1b[0m\nin 0.13s\n"
    output_b = f"{repo}/src/a.py:1: error: boom\nin 9.87s\n"

    signature_a = normalize_error_signature(command, 1, output_a, repo)
    signature_b = normalize_error_signature(command, 1, output_b, repo)

    assert signature_a == signature_b
    assert len(signature_a) == 16


def test_error_signature_changes_with_diagnostics(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    signature_a = normalize_error_signature("cmd", 1, "error: boom\n", repo)
    signature_b = normalize_error_signature("cmd", 1, "error: different\n", repo)

    assert signature_a != signature_b


def test_error_signature_uses_first_five_valid_lines(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    first_five = "\n".join(f"error {index}" for index in range(1, 6))
    output_a = f"{first_five}\nerror 6 original\n"
    output_b = f"{first_five}\nerror 6 changed\n"

    signature_a = normalize_error_signature("cmd", 1, output_a, repo)
    signature_b = normalize_error_signature("cmd", 1, output_b, repo)

    assert signature_a == signature_b


def test_run_gate_command_captures_success(tmp_path: Path) -> None:
    result = run_gate_command(_command("print('ok')"), tmp_path, 30)

    assert result.passed
    assert result.exit_code == 0
    assert "ok" in result.stdout_excerpt
    assert len(result.error_signature) == 16


def test_run_gate_command_captures_failure(tmp_path: Path) -> None:
    code = "import sys; print('boom', file=sys.stderr); sys.exit(3)"

    result = run_gate_command(_command(code), tmp_path, 30)

    assert not result.passed
    assert result.exit_code == 3
    assert "boom" in result.stderr_excerpt


def test_run_gate_command_times_out(tmp_path: Path) -> None:
    command = f"exec {_command('import time; time.sleep(2)')}"

    result = run_gate_command(command, tmp_path, 1)

    assert result.timed_out
    assert result.exit_code is None
    assert not result.passed


def test_run_gate_commands_preserves_order(tmp_path: Path) -> None:
    spec = TaskSpec(
        task_id="TASK-RUNNER",
        title="Runner order",
        tier=1,
        base_commit="a" * 40,
        allowed_files=["src/allowed.py"],
        gate_commands=[
            _command("print('first')"),
            _command("import sys; sys.exit(2)"),
        ],
    )

    results = run_gate_commands(spec, tmp_path)

    assert [result.exit_code for result in results] == [0, 2]
    assert "first" in results[0].stdout_excerpt


def test_gate_report_serializes_status() -> None:
    gate = GateResult(
        command="true",
        exit_code=0,
        timed_out=False,
        duration_seconds=0.01,
        stdout_excerpt="",
        stderr_excerpt="",
        error_signature="0" * 16,
    )
    report = GateReport(
        task_id="TASK-REPORT",
        tier=2,
        base_commit="a" * 40,
        changed_files=("src/allowed.py",),
        scope_violations=(),
        scope_error=None,
        gates=(gate,),
    )

    data = report.to_dict()

    assert data["passed"] is True
    assert data["gates"] == [
        {
            "command": "true",
            "exit_code": 0,
            "timed_out": False,
            "duration_seconds": 0.01,
            "stdout_excerpt": "",
            "stderr_excerpt": "",
            "error_signature": "0" * 16,
            "passed": True,
        }
    ]
