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
    _git(repo, "config", "user.name", "CLI Test")
    _git(repo, "config", "user.email", "cli-test@example.invalid")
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


def test_check_passes_for_valid_spec(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_repo(tmp_path)
    (repo / "src" / "allowed.py").write_text("VALUE = 2\n", encoding="utf-8")
    spec_path = _materialize_spec(repo, tmp_path, "valid_spec.md")
    monkeypatch.chdir(repo)

    result = CliRunner().invoke(app, ["check", str(spec_path)])

    assert result.exit_code == 0, result.output
    assert "SCOPE PASS" in result.output
    assert "GATE PASS" in result.output
    assert "RESULT: PASS" in result.output


def test_check_fails_on_scope_violation(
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
    assert "SCOPE FAIL" in result.output
    assert "src/outside.py" in result.output
    assert "RESULT: FAIL" in result.output


def test_check_fails_when_gate_command_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_repo(tmp_path)
    spec_path = _materialize_spec(repo, tmp_path, "valid_spec.md")
    monkeypatch.chdir(repo)

    result = CliRunner().invoke(app, ["check", str(spec_path)])

    assert result.exit_code == 1, result.output
    assert "SCOPE PASS (0 changed files)" in result.output
    assert "GATE FAIL" in result.output
    assert "RESULT: FAIL" in result.output


def test_template_parses_and_reports_scope_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_repo(tmp_path)
    monkeypatch.chdir(repo)
    template = (
        Path(__file__).resolve().parents[2] / "docs/templates/task-spec.template.md"
    )

    result = CliRunner().invoke(app, ["check", str(template)])

    assert result.exit_code == 2, result.output
    assert "SCOPE ERROR" in result.output
    assert "RESULT: FAIL" in result.output


def test_check_reports_invalid_spec(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_repo(tmp_path)
    monkeypatch.chdir(repo)
    bad_spec = tmp_path / "bad_spec.md"
    bad_spec.write_text("# no frontmatter\n", encoding="utf-8")

    result = CliRunner().invoke(app, ["check", str(bad_spec)])

    assert result.exit_code == 2, result.output
    assert "SPEC INVALID" in result.output
