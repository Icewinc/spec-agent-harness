"""Build compact sandwich review packs from green gate runs."""

from __future__ import annotations

import subprocess
from pathlib import Path

from spec_agent_harness.domain.spec import TaskSpec
from spec_agent_harness.gates.runner import truncate_output
from spec_agent_harness.review.escalation import (
    EscalationError,
    RunState,
    run_dir_for,
    sanitize_text,
)

_DIFF_LIMIT = 16_000
_REVIEW_FOCUS_ITEMS = (
    (
        "- Verify all acceptance criteria and constraints in the frozen "
        "TASK-SPEC are satisfied."
    ),
    (
        "- Check for hidden boundary regressions or unauthorized public "
        "signature changes."
    ),
    (
        "- Inspect for hardcoded paths/secrets, silent error swallowing, "
        "or uncaught exceptions."
    ),
    ("- Confirm there are no out-of-scope side effects or unintended modifications."),
)


class ReviewPackError(RuntimeError):
    """Raised when a sandwich review pack cannot be built or written."""


def is_green_state(state: RunState) -> bool:
    """Return True when the latest run attempt passed every gate cleanly."""
    if not state.last_attempt_passed or not state.attempts:
        return False
    last_attempt = state.attempts[-1]
    return (
        last_attempt.status == "PASS"
        and last_attempt.scope_error is None
        and not last_attempt.scope_violations
        and bool(last_attempt.gates)
        and all(gate.get("passed") is True for gate in last_attempt.gates)
    )


def _fence(text: str, language: str = "") -> str:
    fence = "```"
    while fence in text:
        fence += "`"
    return f"{fence}{language}\n{text.rstrip()}\n{fence}"


def _as_float(value: object) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return 0.0
    return 0.0


def _git_diff(repo_root: Path, base_commit: str) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), "diff", "--no-color", base_commit, "--"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        return f"<git diff failed: {exc}>"
    if result.returncode != 0:
        return f"<git diff failed: {result.stderr.strip()}>"
    return result.stdout


def build_review_pack(
    repo_root: Path,
    spec_raw: str,
    spec: TaskSpec,
    state: RunState,
    diff: str,
) -> str:
    """Build a sandwich review pack Markdown string for a green gate run."""
    if not is_green_state(state):
        raise ReviewPackError("review pack requires a green gate report")

    last_attempt = state.attempts[-1]
    changed_files = (
        sanitize_text(", ".join(last_attempt.changed_files), repo_root)
        if last_attempt.changed_files
        else "(none)"
    )

    lines: list[str] = [
        f"# Review Pack — {spec.task_id}",
        "",
        "## 1. Frozen TASK-SPEC",
        "",
        _fence(sanitize_text(spec_raw, repo_root), "markdown"),
        "",
        "## 2. Gate Summary",
        "",
        "- Result: PASS",
        f"- Base commit: `{sanitize_text(state.base_commit, repo_root)}`",
        f"- Changed files: {changed_files}",
    ]

    for gate in last_attempt.gates:
        command = sanitize_text(str(gate.get("command", "")), repo_root)
        timed_out = bool(gate.get("timed_out", False))
        exit_code = gate.get("exit_code")
        detail = "timeout" if timed_out else f"exit {exit_code}"
        duration = _as_float(gate.get("duration_seconds", 0.0))
        signature = sanitize_text(str(gate.get("error_signature", "")), repo_root)
        lines.append(
            f"- GATE PASS: `{command}` "
            f"({detail}, {duration:.2f}s, signature `{signature}`)"
        )

    sanitized_diff = truncate_output(
        sanitize_text(diff, repo_root),
        limit=_DIFF_LIMIT,
    )
    diff_section = (
        _fence(sanitized_diff, "diff") if sanitized_diff.strip() else "(no changes)"
    )

    lines.extend(
        [
            "",
            "## 3. Git Diff",
            "",
            diff_section,
            "",
            "## 4. Review Focus",
            "",
            *_REVIEW_FOCUS_ITEMS,
            "",
        ]
    )
    return "\n".join(lines)


def write_review_pack(
    repo_root: Path,
    spec_raw: str,
    spec: TaskSpec,
    state: RunState,
) -> Path:
    """Collect ``git diff`` and write ``.harness/runs/<task_id>/review_pack.md``."""
    diff = _git_diff(repo_root, state.base_commit)
    content = build_review_pack(repo_root, spec_raw, spec, state, diff)
    try:
        run_dir = run_dir_for(repo_root, state.task_id)
        run_dir.mkdir(parents=True, exist_ok=True)
        pack_path = run_dir / "review_pack.md"
        pack_path.write_text(content, encoding="utf-8")
    except (EscalationError, OSError) as exc:
        raise ReviewPackError(f"cannot write review pack: {exc}") from exc
    return pack_path


__all__ = [
    "ReviewPackError",
    "build_review_pack",
    "is_green_state",
    "write_review_pack",
]
