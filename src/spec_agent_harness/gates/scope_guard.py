"""Deterministic Git scope guard.

Resolves the frozen baseline, checks worktree cleanliness before execution, and
compares every changed path against the task's allowed-file whitelist.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from spec_agent_harness.domain.spec import SpecParseError, TaskSpec, normalize_repo_path

_SHA_RE = re.compile(r"\A[0-9a-f]{40}\Z")


class ScopeGuardError(RuntimeError):
    """Raised when Git facts required by the scope guard cannot be established."""


class DirtyWorktreeError(ScopeGuardError):
    """Raised when the worktree is not clean at baseline freeze time."""

    def __init__(self, entries: tuple[str, ...]) -> None:
        self.entries: tuple[str, ...] = entries
        preview = ", ".join(entries[:5])
        super().__init__(f"worktree is not clean: {preview}")


class ScopeViolation(ScopeGuardError):
    """Raised when changed paths fall outside the task's allowed files."""

    def __init__(
        self,
        violations: tuple[str, ...],
        changed_files: tuple[str, ...],
    ) -> None:
        self.violations: tuple[str, ...] = violations
        self.changed_files: tuple[str, ...] = changed_files
        super().__init__("scope violation: " + ", ".join(violations))


@dataclass(frozen=True)
class ScopeResult:
    """Structured outcome of a passing scope check."""

    base_commit: str
    changed_files: tuple[str, ...]
    allowed_files: frozenset[str]


def _run_git(repo_root: Path, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
    command = ["git", "-C", str(repo_root), *args]
    try:
        return subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise ScopeGuardError("git executable was not found") from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        raise ScopeGuardError(
            f"git command failed: {' '.join(args)}: {stderr}"
        ) from exc


def resolve_base_commit(repo_root: Path, base_commit: str) -> str:
    """Resolve a ref to the full 40-character commit SHA used as baseline."""
    ref = f"{base_commit}^{{commit}}"
    try:
        result = _run_git(
            repo_root,
            ["rev-parse", "--verify", "--end-of-options", ref],
        )
    except ScopeGuardError as exc:
        raise ScopeGuardError(
            f"cannot resolve base_commit {base_commit!r}: {exc}"
        ) from exc

    sha = result.stdout.strip()
    if _SHA_RE.fullmatch(sha) is None:
        raise ScopeGuardError(
            f"base_commit {base_commit!r} did not resolve to a 40-character SHA"
        )
    return sha


def ensure_clean_worktree(repo_root: Path) -> None:
    """Require an empty ``git status --porcelain`` before execution starts."""
    result = _run_git(
        repo_root,
        ["status", "--porcelain=v1", "--untracked-files=all", "-z"],
    )
    entries = tuple(entry for entry in result.stdout.split("\0") if entry)
    if entries:
        raise DirtyWorktreeError(entries)


def normalize_changed_paths(raw_paths: Iterable[str]) -> tuple[str, ...]:
    """Normalize Git-reported paths and reject ambiguous spellings.

    Backslashes and surrounding whitespace are rejected because they can alias a
    different on-disk path to an allowed whitelist entry.
    """
    normalized: set[str] = set()
    for raw_path in raw_paths:
        if not raw_path:
            continue
        if raw_path != raw_path.strip():
            raise ScopeGuardError(
                f"ambiguous path with surrounding whitespace: {raw_path!r}"
            )
        if "\\" in raw_path:
            raise ScopeGuardError(f"ambiguous path containing backslash: {raw_path!r}")
        try:
            normalized.add(normalize_repo_path(raw_path))
        except SpecParseError as exc:
            raise ScopeGuardError(f"invalid changed path {raw_path!r}: {exc}") from exc
    return tuple(sorted(normalized))


def _collect_changed_files(repo_root: Path, base_sha: str) -> tuple[str, ...]:
    diff = _run_git(
        repo_root,
        ["diff", "--name-only", "-z", "--no-renames", base_sha, "--"],
    )
    untracked = _run_git(
        repo_root,
        ["ls-files", "--others", "--exclude-standard", "-z"],
    )
    return normalize_changed_paths(
        [*diff.stdout.split("\0"), *untracked.stdout.split("\0")]
    )


def collect_changed_files(repo_root: Path, base_commit: str) -> tuple[str, ...]:
    """Return every changed path from ``base_commit`` through the working tree."""
    return _collect_changed_files(
        repo_root, resolve_base_commit(repo_root, base_commit)
    )


def check_scope(repo_root: Path, spec: TaskSpec) -> ScopeResult:
    """Check changed paths against ``spec.allowed_files``.

    Raises:
        ScopeViolation: If any changed path is outside the whitelist.
        ScopeGuardError: If Git facts cannot be established.
    """
    if _SHA_RE.fullmatch(spec.base_commit) is None:
        raise ScopeGuardError(
            f"base_commit must be a full 40-character SHA, got {spec.base_commit!r}"
        )
    base_sha = resolve_base_commit(repo_root, spec.base_commit)
    changed = _collect_changed_files(repo_root, base_sha)
    allowed = frozenset(spec.allowed_files)
    violations = tuple(path for path in changed if path not in allowed)
    if violations:
        raise ScopeViolation(violations, changed)
    return ScopeResult(
        base_commit=base_sha,
        changed_files=changed,
        allowed_files=allowed,
    )


__all__ = [
    "DirtyWorktreeError",
    "ScopeGuardError",
    "ScopeResult",
    "ScopeViolation",
    "check_scope",
    "collect_changed_files",
    "ensure_clean_worktree",
    "normalize_changed_paths",
    "resolve_base_commit",
]
