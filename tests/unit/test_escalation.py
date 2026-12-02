from pathlib import Path

import pytest

from spec_agent_harness.domain.state_machine import (
    FailureKind,
    TaskState,
    TaskStateMachine,
)
from spec_agent_harness.gates.runner import GateReport, GateResult
from spec_agent_harness.review.escalation import (
    AttemptRecord,
    EscalationError,
    RunState,
    load_run_state,
    run_dir_for,
    sanitize_text,
    save_run_state,
)


def _gate(stderr: str = "") -> GateResult:
    return GateResult(
        command="pytest",
        exit_code=1,
        timed_out=False,
        duration_seconds=0.1,
        stdout_excerpt="",
        stderr_excerpt=stderr,
        error_signature="a" * 16,
    )


def _machine() -> TaskStateMachine:
    machine = TaskStateMachine(tier=2)
    machine.start_scout()
    machine.scout_succeeded()
    machine.freeze_spec(approved=True)
    machine.start_execution()
    return machine


def _attempt() -> AttemptRecord:
    return AttemptRecord(
        number=1,
        status="FAIL",
        changed_files=("src/allowed.py",),
        scope_violations=(),
        scope_error=None,
        failure_signature="a" * 16,
        gates=(_gate().to_dict(),),
    )


def test_run_dir_rejects_unsafe_task_ids(tmp_path: Path) -> None:
    for task_id in ("../escape", "a/b", "a\\b", ".hidden", ""):
        with pytest.raises(EscalationError):
            run_dir_for(tmp_path, task_id)


def test_run_dir_uses_expected_location(tmp_path: Path) -> None:
    expected = tmp_path / ".harness" / "runs" / "TASK-001"

    assert run_dir_for(tmp_path, "TASK-001") == expected


def test_sanitize_text_replaces_absolute_paths(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    text = f"\x1b[31m{repo}/src/a.py\x1b[0m and {Path.home()}"

    cleaned = sanitize_text(text, repo)

    assert "<REPO>/src/a.py" in cleaned
    assert "<HOME>" in cleaned
    assert str(repo) not in cleaned
    assert str(Path.home()) not in cleaned


def test_attempt_record_sanitizes_paths(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    report = GateReport(
        task_id="TASK-001",
        tier=2,
        base_commit="a" * 40,
        changed_files=("src/allowed.py",),
        scope_violations=(),
        scope_error=None,
        gates=(_gate(stderr=f"{repo}/src/allowed.py: error"),),
    )

    attempt = AttemptRecord.from_report(
        number=1,
        status="FAIL",
        report=report,
        repo_root=repo,
        failure_signature="a" * 16,
    )
    data = attempt.to_dict()

    assert str(repo) not in str(data)
    assert "<REPO>" in str(data)


def test_run_state_round_trip(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    machine = _machine()
    machine.record_failure(FailureKind.MECHANICAL, "sig")
    state = RunState(
        task_id="TASK-001",
        tier=2,
        base_commit="a" * 40,
        machine=machine,
        attempts=[_attempt()],
        last_attempt_passed=False,
    )

    path = save_run_state(run_dir_for(repo, "TASK-001"), state)
    loaded = load_run_state(run_dir_for(repo, "TASK-001"))

    assert path.exists()
    assert loaded is not None
    assert loaded.machine.state is TaskState.PHASE_3_EXECUTE
    assert loaded.machine.mechanical_retries == 1
    assert loaded.attempts[0].status == "FAIL"
    assert loaded.updated_at is not None


def test_load_run_state_returns_none_when_missing(tmp_path: Path) -> None:
    assert load_run_state(tmp_path / "missing") is None


def test_load_run_state_rejects_corrupt_json(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "state.json").write_text("{not json", encoding="utf-8")

    with pytest.raises(EscalationError):
        load_run_state(run_dir)
