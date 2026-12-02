import json
import re
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from spec_agent_harness.cli.main import app


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return result.stdout


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Escalation Test")
    _git(repo, "config", "user.email", "escalation@example.invalid")
    (repo / "src").mkdir()
    (repo / "src" / "allowed.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "src" / "outside.py").write_text("OUTSIDE = 1\n", encoding="utf-8")
    (repo / ".gitignore").write_text(".harness/\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "baseline")
    return repo


def _fixture(name: str) -> Path:
    return Path(__file__).resolve().parents[1] / "fixtures" / name


def _materialize_spec(repo: Path, tmp_path: Path, name: str) -> Path:
    base_sha = _git(repo, "rev-parse", "HEAD").strip()
    raw = _fixture(name).read_text(encoding="utf-8")
    path = tmp_path / name
    path.write_text(raw.replace("0" * 40, base_sha), encoding="utf-8")
    return path


def _read_json(path: Path) -> dict[str, object]:
    return json.loads(path.read_text(encoding="utf-8"))


def test_scope_violation_fuses_and_writes_packet(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_repo(tmp_path)
    (repo / "src" / "outside.py").write_text("OUTSIDE = 2\n", encoding="utf-8")
    spec_path = _materialize_spec(repo, tmp_path, "invalid_scope_spec.md")
    monkeypatch.chdir(repo)

    result = CliRunner().invoke(
        app,
        ["check", str(spec_path)],
    )

    assert result.exit_code == 1, result.output
    run_dir = repo / ".harness" / "runs" / "TASK-INVALID-SCOPE"
    state = _read_json(run_dir / "state.json")
    assert re.fullmatch(r"[0-9a-f]{40}", str(state["base_commit"]))
    assert state["state_machine"]["state"] == "FUSE_BLOWN"
    assert state["attempts"][-1]["status"] == "FUSE_BLOWN"
    assert "src/outside.py" in state["attempts"][-1]["changed_files"]

    packet = (run_dir / "escalation_packet.md").read_text(encoding="utf-8")
    assert "## 1. Frozen TASK-SPEC" in packet
    assert "## 3. Git Diff" in packet
    assert "src/outside.py" in packet
    assert str(repo) not in packet


def test_passing_run_transitions_to_phase_4_review(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_repo(tmp_path)
    (repo / "src" / "allowed.py").write_text("VALUE = 2\n", encoding="utf-8")
    spec_path = _materialize_spec(repo, tmp_path, "valid_spec.md")
    monkeypatch.chdir(repo)

    result = CliRunner().invoke(app, ["check", str(spec_path)])

    assert result.exit_code == 0, result.output
    state = _read_json(repo / ".harness" / "runs" / "TASK-VALID" / "state.json")
    assert state["state_machine"]["state"] == "PHASE_4_REVIEW"
    assert state["last_attempt_passed"] is True
    assert state["attempts"][-1]["status"] == "PASS"


def test_tier1_passing_run_transitions_to_done(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_repo(tmp_path)
    (repo / "src" / "allowed.py").write_text("VALUE = 2\n", encoding="utf-8")
    base_sha = _git(repo, "rev-parse", "HEAD").strip()
    spec_path = tmp_path / "tier1_spec.md"
    spec_path.write_text(
        "---\n"
        'task_id: "TASK-TIER1"\n'
        'title: "Tier 1 passing task"\n'
        "tier: 1\n"
        f'base_commit: "{base_sha}"\n'
        "allowed_files:\n"
        '  - "src/allowed.py"\n'
        "gate_commands:\n"
        "  - \"grep -q 'VALUE = 2' src/allowed.py\"\n"
        "---\n"
        "\n"
        "# TASK-SPEC: Tier 1 passing task\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(repo)

    result = CliRunner().invoke(app, ["check", str(spec_path)])

    assert result.exit_code == 0, result.output
    state = _read_json(repo / ".harness" / "runs" / "TASK-TIER1" / "state.json")
    assert state["state_machine"]["state"] == "DONE"


def test_repeated_gate_failure_fuses_after_two_attempts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_repo(tmp_path)
    (repo / "src" / "allowed.py").write_text("VALUE = 99\n", encoding="utf-8")
    base_sha = _git(repo, "rev-parse", "HEAD").strip()
    spec_path = tmp_path / "streak_spec.md"
    spec_path.write_text(
        "---\n"
        'task_id: "TASK-STREAK"\n'
        'title: "Repeated gate failure"\n'
        "tier: 2\n"
        f'base_commit: "{base_sha}"\n'
        "allowed_files:\n"
        '  - "src/allowed.py"\n'
        "gate_commands:\n"
        '  - "pwd && false"\n'
        "max_mechanical_retries: 2\n"
        "gate_timeout_seconds: 60\n"
        "---\n"
        "\n"
        "# TASK-SPEC: Repeated gate failure\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(repo)
    run_dir = repo / ".harness" / "runs" / "TASK-STREAK"

    first = CliRunner().invoke(app, ["check", str(spec_path)])

    assert first.exit_code == 1, first.output
    first_state = _read_json(run_dir / "state.json")
    assert first_state["state_machine"]["state"] == "PHASE_3_EXECUTE"
    assert first_state["state_machine"]["mechanical_retries"] == 1
    assert first_state["attempts"][-1]["status"] == "FAIL"
    assert not (run_dir / "escalation_packet.md").exists()

    second = CliRunner().invoke(app, ["check", str(spec_path)])

    assert second.exit_code == 1, second.output
    second_state = _read_json(run_dir / "state.json")
    assert second_state["state_machine"]["state"] == "FUSE_BLOWN"
    assert (
        second_state["state_machine"]["fuse_reason"]
        == "repeated identical error signature"
    )
    assert len(second_state["attempts"]) == 2
    assert second_state["attempts"][-1]["status"] == "FUSE_BLOWN"

    packet = (run_dir / "escalation_packet.md").read_text(encoding="utf-8")
    assert "## 4. Gate Results" in packet
    assert "pwd && false" in packet
    assert "<REPO>" in packet
    assert str(repo) not in packet
    assert "repeated identical error signature" in packet
