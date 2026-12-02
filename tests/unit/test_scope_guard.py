import pytest

from spec_agent_harness.gates.scope_guard import (
    DirtyWorktreeError,
    ScopeGuardError,
    ScopeViolation,
    normalize_changed_paths,
)


def test_normalize_changed_paths_dedupes_and_sorts() -> None:
    paths = ["./src/b.py", "src//a.py", "src/a.py", ""]

    assert normalize_changed_paths(paths) == ("src/a.py", "src/b.py")


def test_normalize_changed_paths_rejects_backslash() -> None:
    with pytest.raises(ScopeGuardError, match="backslash"):
        normalize_changed_paths(["src\\outside.py"])


def test_normalize_changed_paths_rejects_surrounding_whitespace() -> None:
    with pytest.raises(ScopeGuardError, match="whitespace"):
        normalize_changed_paths([" src/outside.py"])


def test_scope_violation_exposes_paths() -> None:
    violation = ScopeViolation(
        ("src/outside.py",),
        ("src/allowed.py", "src/outside.py"),
    )

    assert violation.violations == ("src/outside.py",)
    assert "src/outside.py" in str(violation)


def test_dirty_worktree_error_exposes_entries() -> None:
    error = DirtyWorktreeError(("?? src/new.py",))

    assert error.entries == ("?? src/new.py",)
    assert "not clean" in str(error)
