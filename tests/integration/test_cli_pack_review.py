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
    _git(repo, "config", "user.name", "Pack Review Test")
    _git(repo, "config", "user.email", "pack-review@example.invalid")
    (repo / "src").mkdir()
    (repo / "src" / "allowed.py").write_text("VALUE = 1\n", encoding="utf-8")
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


def test_pack_review_succeeds_after_green_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_repo(tmp_path)
    (repo / "src" / "allowed.py").write_text("VALUE = 2\n", encoding="utf-8")
    spec_path = _materialize_spec(repo, tmp_path, "valid_spec.md")
    monkeypatch.chdir(repo)

    check_result = CliRunner().invoke(app, ["check", str(spec_path)])
    assert check_result.exit_code == 0, check_result.output

    pack_result = CliRunner().invoke(app, ["pack-review", str(spec_path)])

    assert pack_result.exit_code == 0, pack_result.output
    assert "REVIEW PACK:" in pack_result.output
    pack_path = repo / ".harness" / "runs" / "TASK-VALID" / "review_pack.md"
    assert pack_path.exists()
    content = pack_path.read_text(encoding="utf-8")
    assert "# Review Pack — TASK-VALID" in content
    assert "## 1. Frozen TASK-SPEC" in content
    assert "## 2. Gate Summary" in content
    assert "## 3. Git Diff" in content
    assert "## 4. Review Focus" in content
    assert "+VALUE = 2" in content
    assert str(repo) not in content


def test_pack_review_exits_1_when_last_check_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_repo(tmp_path)
    spec_path = _materialize_spec(repo, tmp_path, "valid_spec.md")
    monkeypatch.chdir(repo)

    check_result = CliRunner().invoke(app, ["check", str(spec_path)])
    assert check_result.exit_code == 1, check_result.output

    pack_result = CliRunner().invoke(app, ["pack-review", str(spec_path)])

    assert pack_result.exit_code == 1, pack_result.output
    assert "REVIEW PACK ERROR: last gate report is not green" in pack_result.output
    pack_path = repo / ".harness" / "runs" / "TASK-VALID" / "review_pack.md"
    assert not pack_path.exists()


def test_pack_review_exits_2_when_no_run_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_repo(tmp_path)
    spec_path = _materialize_spec(repo, tmp_path, "valid_spec.md")
    monkeypatch.chdir(repo)

    pack_result = CliRunner().invoke(app, ["pack-review", str(spec_path)])

    assert pack_result.exit_code == 2, pack_result.output
    assert (
        "REVIEW PACK ERROR: no run state; run harness check first" in pack_result.output
    )


def test_pack_review_exits_2_on_invalid_spec(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_repo(tmp_path)
    monkeypatch.chdir(repo)
    bad_spec = tmp_path / "bad_spec.md"
    bad_spec.write_text("# missing frontmatter\n", encoding="utf-8")

    pack_result = CliRunner().invoke(app, ["pack-review", str(bad_spec)])

    assert pack_result.exit_code == 2, pack_result.output
    assert "SPEC INVALID" in pack_result.output
