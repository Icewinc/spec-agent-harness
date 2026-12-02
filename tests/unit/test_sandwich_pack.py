import subprocess
from pathlib import Path

import pytest

from spec_agent_harness.domain.spec import TaskSpec, parse_task_spec
from spec_agent_harness.domain.state_machine import TaskStateMachine
from spec_agent_harness.review.escalation import AttemptRecord, RunState
from spec_agent_harness.review.sandwich_pack import (
    ReviewPackError,
    build_review_pack,
    write_review_pack,
)


def _spec_raw(command: str = "uv run pytest") -> str:
    return (
        "---\n"
        'task_id: "TASK-008"\n'
        'title: "Sandwich pack unit test"\n'
        "tier: 2\n"
        'base_commit: "HEAD"\n'
        "allowed_files:\n"
        '  - "src/allowed.py"\n'
        "gate_commands:\n"
        f'  - "{command}"\n'
        "---\n"
        "\n"
        "# TASK-SPEC: Sandwich pack unit test\n"
    )


def _spec(command: str = "uv run pytest") -> TaskSpec:
    return parse_task_spec(_spec_raw(command))


def _machine() -> TaskStateMachine:
    machine = TaskStateMachine(tier=2)
    machine.start_scout()
    machine.scout_succeeded()
    machine.freeze_spec(approved=True)
    machine.start_execution()
    return machine


def _passing_gate(
    command: str = "uv run pytest", passed: bool = True
) -> dict[str, object]:
    return {
        "command": command,
        "exit_code": 0 if passed else 1,
        "timed_out": False,
        "duration_seconds": 0.12,
        "stdout_excerpt": "ok",
        "stderr_excerpt": "",
        "error_signature": "0123456789abcdef",
        "passed": passed,
    }


def _run_state(
    *,
    base_commit: str = "a" * 40,
    last_attempt_passed: bool = True,
    status: str = "PASS",
    gates: tuple[dict[str, object], ...] | None = None,
) -> RunState:
    attempt = AttemptRecord(
        number=1,
        status=status,
        changed_files=("src/allowed.py",),
        scope_violations=(),
        scope_error=None,
        failure_signature=None,
        gates=(_passing_gate(),) if gates is None else gates,
    )
    return RunState(
        task_id="TASK-008",
        tier=2,
        base_commit=base_commit,
        machine=_machine(),
        attempts=[attempt],
        last_attempt_passed=last_attempt_passed,
    )


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return result.stdout


def test_build_review_pack_renders_all_required_sections(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    spec_raw = _spec_raw()
    spec = parse_task_spec(spec_raw)
    state = _run_state()
    diff = (
        "diff --git a/src/allowed.py b/src/allowed.py\n"
        "--- a/src/allowed.py\n"
        "+++ b/src/allowed.py\n"
        "@@ -1 +1 @@\n"
        "-VALUE = 1\n"
        "+VALUE = 2\n"
    )

    pack = build_review_pack(repo, spec_raw, spec, state, diff)

    assert "# Review Pack — TASK-008" in pack
    assert "## 1. Frozen TASK-SPEC" in pack
    assert "## 2. Gate Summary" in pack
    assert "## 3. Git Diff" in pack
    assert "## 4. Review Focus" in pack
    assert 'task_id: "TASK-008"' in pack
    assert "Result: PASS" in pack
    assert "uv run pytest" in pack
    assert "0123456789abcdef" in pack
    assert "+VALUE = 2" in pack
    assert "acceptance criteria" in pack


def test_build_review_pack_rejects_non_green_run_state(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    spec_raw = _spec_raw()
    spec = parse_task_spec(spec_raw)
    state = _run_state(last_attempt_passed=False, status="FAIL")

    with pytest.raises(ReviewPackError, match="green gate report"):
        build_review_pack(repo, spec_raw, spec, state, "")


def test_build_review_pack_rejects_failed_gate_dict(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    spec_raw = _spec_raw()
    spec = parse_task_spec(spec_raw)
    state = _run_state(gates=(_passing_gate(passed=False),))

    with pytest.raises(ReviewPackError, match="green gate report"):
        build_review_pack(repo, spec_raw, spec, state, "")


def test_build_review_pack_rejects_empty_gates(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    spec_raw = _spec_raw()
    spec = parse_task_spec(spec_raw)
    state = _run_state(gates=())

    with pytest.raises(ReviewPackError, match="green gate report"):
        build_review_pack(repo, spec_raw, spec, state, "")


def test_build_review_pack_sanitizes_paths_and_handles_empty_diff(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    home = str(Path.home())
    cmd = f"python {repo}/scripts/check.py --home {home}"
    spec_raw = _spec_raw(command=cmd) + f"\nRepo path: {repo}\nHome path: {home}\n"
    spec = parse_task_spec(spec_raw)
    state = _run_state(gates=(_passing_gate(command=cmd),))
    diff = f"+++ {repo}/src/allowed.py\n+HOME_PATH = '{home}'\n"

    pack = build_review_pack(repo, spec_raw, spec, state, diff)

    assert str(repo) not in pack
    assert home not in pack
    assert "<REPO>" in pack
    assert "<HOME>" in pack

    empty_pack = build_review_pack(repo, spec_raw, spec, state, "   \n")
    assert "(no changes)" in empty_pack


def test_build_review_pack_truncates_large_diff(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    spec_raw = _spec_raw()
    spec = parse_task_spec(spec_raw)
    state = _run_state()
    huge_diff = "x" * 20_000

    pack = build_review_pack(repo, spec_raw, spec, state, huge_diff)

    assert "...[truncated]..." in pack


def test_write_review_pack_writes_diff_in_temp_git_repo(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Sandwich Test")
    _git(repo, "config", "user.email", "sandwich@example.invalid")
    (repo / "src").mkdir()
    (repo / "src" / "allowed.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / ".gitignore").write_text(".harness/\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "baseline")
    base_sha = _git(repo, "rev-parse", "HEAD").strip()

    (repo / "src" / "allowed.py").write_text("VALUE = 2\n", encoding="utf-8")
    spec_raw = _spec_raw()
    spec = parse_task_spec(spec_raw)
    state = _run_state(base_commit=base_sha)

    pack_path = write_review_pack(repo, spec_raw, spec, state)

    assert pack_path == repo / ".harness" / "runs" / "TASK-008" / "review_pack.md"
    assert pack_path.exists()
    content = pack_path.read_text(encoding="utf-8")
    assert "+VALUE = 2" in content
    assert str(repo) not in content


def test_write_review_pack_records_git_diff_error_without_crashing(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "not-a-git-repo"
    repo.mkdir()
    spec_raw = _spec_raw()
    spec = parse_task_spec(spec_raw)
    state = _run_state(base_commit="deadbeef" * 5)

    pack_path = write_review_pack(repo, spec_raw, spec, state)

    assert pack_path.exists()
    content = pack_path.read_text(encoding="utf-8")
    assert "<git diff failed:" in content
