import subprocess
from pathlib import Path

import pytest

from spec_agent_harness.domain.spec import TaskSpec
from spec_agent_harness.gates.scope_guard import (
    DirtyWorktreeError,
    ScopeGuardError,
    ScopeViolation,
    check_scope,
    ensure_clean_worktree,
    resolve_base_commit,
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


def _init_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Scope Guard Test")
    _git(repo, "config", "user.email", "scope-guard@example.invalid")
    (repo / "src").mkdir()
    (repo / "tests").mkdir()
    (repo / "src" / "allowed.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "src" / "outside.py").write_text("OUTSIDE = 1\n", encoding="utf-8")
    (repo / "tests" / "test_allowed.py").write_text("", encoding="utf-8")
    (repo / ".gitignore").write_text(".harness/\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "baseline")
    base = _git(repo, "rev-parse", "HEAD").strip()
    return repo, base


def _spec(base_commit: str, allowed_files: list[str] | None = None) -> TaskSpec:
    return TaskSpec(
        task_id="TASK-003",
        title="Scope guard integration test",
        tier=2,
        base_commit=base_commit,
        allowed_files=allowed_files or ["src/allowed.py"],
        gate_commands=["true"],
    )


def test_in_scope_modification_passes(tmp_path: Path) -> None:
    repo, base = _init_repo(tmp_path)
    (repo / "src" / "allowed.py").write_text("VALUE = 2\n", encoding="utf-8")

    result = check_scope(repo, _spec(base))

    assert result.base_commit == base
    assert result.changed_files == ("src/allowed.py",)


def test_out_of_scope_tracked_modification_is_blocked(tmp_path: Path) -> None:
    repo, base = _init_repo(tmp_path)
    (repo / "src" / "outside.py").write_text("OUTSIDE = 2\n", encoding="utf-8")

    with pytest.raises(ScopeViolation) as exc_info:
        check_scope(repo, _spec(base))

    assert exc_info.value.violations == ("src/outside.py",)


def test_staged_out_of_scope_change_is_blocked(tmp_path: Path) -> None:
    repo, base = _init_repo(tmp_path)
    (repo / "src" / "outside.py").write_text("OUTSIDE = 2\n", encoding="utf-8")
    _git(repo, "add", "src/outside.py")

    with pytest.raises(ScopeViolation) as exc_info:
        check_scope(repo, _spec(base))

    assert "src/outside.py" in exc_info.value.violations


def test_committed_out_of_scope_change_is_blocked(tmp_path: Path) -> None:
    repo, base = _init_repo(tmp_path)
    (repo / "src" / "outside.py").write_text("OUTSIDE = 2\n", encoding="utf-8")
    _git(repo, "add", "src/outside.py")
    _git(repo, "commit", "-m", "out of scope change")

    with pytest.raises(ScopeViolation) as exc_info:
        check_scope(repo, _spec(base))

    assert "src/outside.py" in exc_info.value.violations


def test_untracked_file_is_blocked(tmp_path: Path) -> None:
    repo, base = _init_repo(tmp_path)
    (repo / "src" / "new_file.py").write_text("NEW = 1\n", encoding="utf-8")

    with pytest.raises(ScopeViolation) as exc_info:
        check_scope(repo, _spec(base))

    assert "src/new_file.py" in exc_info.value.violations


def test_gitignored_file_is_ignored_by_scope_guard(tmp_path: Path) -> None:
    repo, base = _init_repo(tmp_path)
    harness_dir = repo / ".harness"
    harness_dir.mkdir()
    (harness_dir / "NOTES.md").write_text("private\n", encoding="utf-8")

    ensure_clean_worktree(repo)
    result = check_scope(repo, _spec(base))

    assert result.changed_files == ()


def test_allowed_path_forms_are_normalized(tmp_path: Path) -> None:
    repo, base = _init_repo(tmp_path)
    (repo / "src" / "allowed.py").write_text("VALUE = 2\n", encoding="utf-8")

    result = check_scope(
        repo,
        _spec(base, allowed_files=["./src/allowed.py", "src//allowed.py"]),
    )

    assert result.changed_files == ("src/allowed.py",)


def test_backslash_changed_path_is_rejected(tmp_path: Path) -> None:
    repo, base = _init_repo(tmp_path)
    (repo / "src\\outside.py").write_text("BYPASS = 1\n", encoding="utf-8")

    with pytest.raises(ScopeGuardError, match="backslash"):
        check_scope(repo, _spec(base))


def test_whitespace_changed_path_is_rejected(tmp_path: Path) -> None:
    repo, base = _init_repo(tmp_path)
    bypass_dir = repo / " src"
    bypass_dir.mkdir()
    (bypass_dir / "allowed.py").write_text("BYPASS = 1\n", encoding="utf-8")

    with pytest.raises(ScopeGuardError, match="whitespace"):
        check_scope(repo, _spec(base))


def test_clean_worktree_passes_for_fresh_repo(tmp_path: Path) -> None:
    repo, _ = _init_repo(tmp_path)

    ensure_clean_worktree(repo)


def test_clean_worktree_rejects_modified_file(tmp_path: Path) -> None:
    repo, _ = _init_repo(tmp_path)
    (repo / "src" / "allowed.py").write_text("VALUE = 2\n", encoding="utf-8")

    with pytest.raises(DirtyWorktreeError):
        ensure_clean_worktree(repo)


def test_clean_worktree_rejects_untracked_file(tmp_path: Path) -> None:
    repo, _ = _init_repo(tmp_path)
    (repo / "src" / "new_file.py").write_text("NEW = 1\n", encoding="utf-8")

    with pytest.raises(DirtyWorktreeError):
        ensure_clean_worktree(repo)


def test_check_scope_rejects_dynamic_or_short_base_ref(tmp_path: Path) -> None:
    repo, base = _init_repo(tmp_path)

    with pytest.raises(ScopeGuardError, match="40-character SHA"):
        check_scope(repo, _spec("HEAD"))

    with pytest.raises(ScopeGuardError, match="40-character SHA"):
        check_scope(repo, _spec(base[:8]))


def test_resolve_base_commit_returns_full_sha(tmp_path: Path) -> None:
    repo, base = _init_repo(tmp_path)

    assert resolve_base_commit(repo, "HEAD") == base
    assert resolve_base_commit(repo, base[:8]) == base


def test_resolve_base_commit_rejects_unknown_ref(tmp_path: Path) -> None:
    repo, _ = _init_repo(tmp_path)

    with pytest.raises(ScopeGuardError, match="cannot resolve"):
        resolve_base_commit(repo, "does-not-exist")
