"""Unit tests for ``harness check`` and public ``record_run`` persistence."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from spec_agent_harness.cli import main as cli_main
from spec_agent_harness.domain.spec import parse_task_spec
from spec_agent_harness.gates.runner import GateReport, GateResult
from spec_agent_harness.review.escalation import load_run_state, run_dir_for
from spec_agent_harness.review.run_state import record_run


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return result.stdout


def _init_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "CLI Unit Test")
    _git(repo, "config", "user.email", "cli-unit@example.invalid")
    (repo / "src").mkdir()
    (repo / "src" / "allowed.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / ".gitignore").write_text(".harness/\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "baseline")
    return repo, _git(repo, "rev-parse", "HEAD").strip()


def _write_spec(
    repo: Path,
    base_commit: str,
    *,
    task_id: str = "CLI-UNIT-1",
    gate_command: str = "true",
) -> tuple[Path, str]:
    raw = (
        "---\n"
        f"task_id: {task_id}\n"
        "title: CLI check unit test\n"
        "tier: 3\n"
        f"base_commit: {base_commit}\n"
        "allowed_files:\n"
        "  - SPEC.md\n"
        "  - src/allowed.py\n"
        "forbidden_actions: []\n"
        "gate_commands:\n"
        f"  - {json.dumps(gate_command)}\n"
        "max_mechanical_retries: 2\n"
        "gate_timeout_seconds: 60\n"
        "---\n"
        "# CLI check unit test\n"
    )
    path = repo / "SPEC.md"
    path.write_text(raw, encoding="utf-8")
    return path, raw


def test_cli_check_persists_run_state_via_public_record_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, base_commit = _init_repo(tmp_path)
    spec_path, raw = _write_spec(repo, base_commit)
    monkeypatch.chdir(repo)

    assert not hasattr(cli_main, "_record_run")
    assert cli_main.record_run is record_run

    result = CliRunner().invoke(cli_main.app, ["check", str(spec_path)])

    assert result.exit_code == 0, result.output
    run_dir = run_dir_for(repo, "CLI-UNIT-1")
    assert (run_dir / "spec.md").read_text(encoding="utf-8") == raw
    state = load_run_state(run_dir)
    assert state is not None
    assert state.task_id == "CLI-UNIT-1"
    assert state.base_commit == base_commit
    assert state.last_attempt_passed is True
    assert state.machine.state.value == "PHASE_4_REVIEW"
    assert len(state.attempts) == 1
    assert state.attempts[0].status == "PASS"


def test_record_run_preserves_mechanical_retry_and_escalation_format(
    tmp_path: Path,
) -> None:
    repo, base_commit = _init_repo(tmp_path)
    _spec_path, raw = _write_spec(repo, base_commit, task_id="CLI-UNIT-FUSE")
    spec = parse_task_spec(raw)
    failing_gate = GateResult(
        command="pytest",
        exit_code=1,
        timed_out=False,
        duration_seconds=0.1,
        stdout_excerpt="",
        stderr_excerpt="AssertionError: boom",
        error_signature="deadbeefcafebabe",
    )
    report = GateReport(
        task_id=spec.task_id,
        tier=spec.tier,
        base_commit=base_commit,
        changed_files=("SPEC.md",),
        scope_violations=(),
        scope_error=None,
        gates=(failing_gate,),
    )

    assert record_run(repo, raw, spec, report) is None
    packet = record_run(repo, raw, spec, report)

    assert packet is not None
    assert packet.name == "escalation_packet.md"
    state = load_run_state(run_dir_for(repo, "CLI-UNIT-FUSE"))
    assert state is not None
    assert state.last_attempt_passed is False
    assert state.machine.state.value == "FUSE_BLOWN"
    assert [attempt.status for attempt in state.attempts] == ["FAIL", "FUSE_BLOWN"]
