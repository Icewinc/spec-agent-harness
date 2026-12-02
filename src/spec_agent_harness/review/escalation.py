"""Persist run state and build compact escalation packets."""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from spec_agent_harness.domain.spec import TaskSpec
from spec_agent_harness.domain.state_machine import TaskState, TaskStateMachine
from spec_agent_harness.gates.runner import GateReport, truncate_output

_ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|[@-Z\\-_])")
_DIFF_LIMIT = 16_000


class EscalationError(RuntimeError):
    """Raised when run state or escalation artifacts cannot be produced."""


def _path_replacements(repo_root: Path) -> tuple[tuple[str, str], ...]:
    home = Path.home()
    temp_dir = tempfile.gettempdir()
    physical_temp = str(Path(temp_dir).resolve())
    repo_resolved = str(repo_root.resolve())
    candidates = [
        (str(repo_root), "<REPO>"),
        (repo_resolved, "<REPO>"),
        (str(home), "<HOME>"),
        (str(home.resolve()), "<HOME>"),
        (temp_dir, "<REPO>"),
        (physical_temp, "<REPO>"),
    ]
    if repo_resolved.startswith(f"{physical_temp}/"):
        candidates.append((temp_dir + repo_resolved[len(physical_temp) :], "<REPO>"))
    unique: dict[str, str] = {}
    for prefix, replacement in candidates:
        if prefix and prefix not in {"/", "\\"}:
            unique.setdefault(prefix, replacement)
    return tuple(sorted(unique.items(), key=lambda item: len(item[0]), reverse=True))


def sanitize_text(text: str, repo_root: Path) -> str:
    """Remove ANSI codes and replace local absolute paths with placeholders."""
    cleaned = _ANSI_RE.sub("", text)
    replacements = dict(_path_replacements(repo_root))
    if not replacements:
        return cleaned
    pattern = re.compile("|".join(re.escape(prefix) for prefix in replacements))
    return pattern.sub(lambda match: replacements[match.group(0)], cleaned)


def run_dir_for(repo_root: Path, task_id: str) -> Path:
    """Return the private run directory, rejecting path-traversal task IDs."""
    if (
        not task_id
        or task_id.startswith(".")
        or "/" in task_id
        or "\\" in task_id
        or "\x00" in task_id
    ):
        raise EscalationError(f"unsafe task_id for run directory: {task_id!r}")
    return repo_root / ".harness" / "runs" / task_id


@dataclass
class AttemptRecord:
    """One ``harness check`` attempt stored in ``state.json``."""

    number: int
    status: str
    changed_files: tuple[str, ...]
    scope_violations: tuple[str, ...]
    scope_error: str | None
    failure_signature: str | None
    gates: tuple[dict[str, object], ...]

    @classmethod
    def from_report(
        cls,
        number: int,
        status: str,
        report: GateReport,
        repo_root: Path,
        failure_signature: str | None = None,
    ) -> AttemptRecord:
        gates: list[dict[str, object]] = []
        for gate in report.gates:
            data = gate.to_dict()
            data["command"] = sanitize_text(str(data["command"]), repo_root)
            data["stdout_excerpt"] = sanitize_text(
                str(data["stdout_excerpt"]), repo_root
            )
            data["stderr_excerpt"] = sanitize_text(
                str(data["stderr_excerpt"]), repo_root
            )
            gates.append(data)
        return cls(
            number=number,
            status=status,
            changed_files=report.changed_files,
            scope_violations=report.scope_violations,
            scope_error=(
                sanitize_text(report.scope_error, repo_root)
                if report.scope_error is not None
                else None
            ),
            failure_signature=failure_signature,
            gates=tuple(gates),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "number": self.number,
            "status": self.status,
            "changed_files": list(self.changed_files),
            "scope_violations": list(self.scope_violations),
            "scope_error": self.scope_error,
            "failure_signature": self.failure_signature,
            "gates": list(self.gates),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AttemptRecord:
        return cls(
            number=int(data["number"]),
            status=str(data["status"]),
            changed_files=tuple(str(item) for item in data["changed_files"]),
            scope_violations=tuple(str(item) for item in data["scope_violations"]),
            scope_error=(
                None if data.get("scope_error") is None else str(data["scope_error"])
            ),
            failure_signature=(
                None
                if data.get("failure_signature") is None
                else str(data["failure_signature"])
            ),
            gates=tuple(dict(item) for item in data["gates"]),
        )


@dataclass
class RunState:
    """Persistent trace for one task across ``harness check`` invocations."""

    task_id: str
    tier: int
    base_commit: str
    machine: TaskStateMachine
    attempts: list[AttemptRecord] = field(default_factory=list)
    last_attempt_passed: bool = False
    updated_at: str | None = None

    def to_dict(self) -> dict[str, object]:
        machine = self.machine
        return {
            "task_id": self.task_id,
            "tier": self.tier,
            "base_commit": self.base_commit,
            "last_attempt_passed": self.last_attempt_passed,
            "updated_at": self.updated_at,
            "state_machine": {
                "state": machine.state.value,
                "tier": machine.tier,
                "max_mechanical_retries": machine.max_mechanical_retries,
                "mechanical_retries": machine.mechanical_retries,
                "last_error_signature": machine.last_error_signature,
                "consecutive_same_signature": machine.consecutive_same_signature,
                "fuse_reason": machine.fuse_reason,
            },
            "attempts": [attempt.to_dict() for attempt in self.attempts],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunState:
        machine_data = data["state_machine"]
        machine = TaskStateMachine(
            tier=int(machine_data["tier"]),
            max_mechanical_retries=int(machine_data["max_mechanical_retries"]),
            state=TaskState(str(machine_data["state"])),
            mechanical_retries=int(machine_data["mechanical_retries"]),
            last_error_signature=(
                None
                if machine_data.get("last_error_signature") is None
                else str(machine_data["last_error_signature"])
            ),
            consecutive_same_signature=int(machine_data["consecutive_same_signature"]),
            fuse_reason=(
                None
                if machine_data.get("fuse_reason") is None
                else str(machine_data["fuse_reason"])
            ),
        )
        return cls(
            task_id=str(data["task_id"]),
            tier=int(data["tier"]),
            base_commit=str(data["base_commit"]),
            machine=machine,
            attempts=[AttemptRecord.from_dict(item) for item in data["attempts"]],
            last_attempt_passed=bool(data["last_attempt_passed"]),
            updated_at=(
                None if data.get("updated_at") is None else str(data["updated_at"])
            ),
        )


def load_run_state(run_dir: Path) -> RunState | None:
    """Load ``state.json`` or return ``None`` when the run has not started."""
    state_path = run_dir / "state.json"
    if not state_path.exists():
        return None
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return RunState.from_dict(data)
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise EscalationError(
            f"cannot load run state from {state_path}: {exc}"
        ) from exc


def save_run_state(run_dir: Path, state: RunState) -> Path:
    """Write ``state.json`` under ``.harness/runs/<task_id>/``."""
    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        state.updated_at = datetime.now(UTC).isoformat()
        state_path = run_dir / "state.json"
        state_path.write_text(
            json.dumps(state.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        raise EscalationError(f"cannot save run state: {exc}") from exc
    return state_path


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


def _fence(text: str, language: str = "") -> str:
    fence = "```"
    while fence in text:
        fence += "`"
    return f"{fence}{language}\n{text.rstrip()}\n{fence}"


def write_escalation_packet(
    repo_root: Path,
    spec_raw: str,
    spec: TaskSpec,
    state: RunState,
    report: GateReport,
) -> Path:
    """Write ``escalation_packet.md`` for a fused task."""
    run_dir = run_dir_for(repo_root, state.task_id)
    last_attempt = state.attempts[-1] if state.attempts else None
    diff = truncate_output(
        _git_diff(repo_root, state.base_commit),
        limit=_DIFF_LIMIT,
    )
    lines: list[str] = [
        f"# Escalation Packet — {spec.task_id}",
        "",
        "## 1. Frozen TASK-SPEC",
        "",
        _fence(sanitize_text(spec_raw, repo_root), "markdown"),
        "",
        "## 2. Scope",
        "",
        f"- Base commit: `{state.base_commit}`",
        (
            f"- Changed files: {', '.join(last_attempt.changed_files)}"
            if last_attempt is not None and last_attempt.changed_files
            else "- Changed files: (none)"
        ),
        (
            f"- Violations: {', '.join(last_attempt.scope_violations)}"
            if last_attempt is not None and last_attempt.scope_violations
            else "- Violations: (none)"
        ),
    ]
    if last_attempt is not None and last_attempt.scope_error is not None:
        lines.append(f"- Scope error: {last_attempt.scope_error}")
    lines.extend(
        [
            "",
            "## 3. Git Diff",
            "",
            _fence(sanitize_text(diff, repo_root), "diff"),
            "",
            "## 4. Gate Results",
            "",
            f"- Result: {'PASS' if report.passed else 'FAIL'}",
        ]
    )
    for gate in report.gates:
        status = "PASS" if gate.passed else "FAIL"
        detail = "timeout" if gate.timed_out else f"exit {gate.exit_code}"
        command = sanitize_text(gate.command, repo_root)
        lines.append(
            f"- GATE {status}: `{command}` ({detail}, {gate.duration_seconds:.2f}s)"
        )
        if not gate.passed:
            lines.append(f"  - signature: `{gate.error_signature}`")
            output = gate.stderr_excerpt or gate.stdout_excerpt
            lines.extend(["", _fence(sanitize_text(output, repo_root), "text")])
    lines.extend(
        [
            "",
            "## 5. Run Trace",
            "",
            f"- Attempts: {len(state.attempts)}",
            f"- State: {state.machine.state.value}",
        ]
    )
    if state.machine.fuse_reason is not None:
        lines.append(f"- Fuse reason: {state.machine.fuse_reason}")
    lines.append("")

    packet_path = run_dir / "escalation_packet.md"
    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        packet_path.write_text("\n".join(lines), encoding="utf-8")
    except OSError as exc:
        raise EscalationError(f"cannot write escalation packet: {exc}") from exc
    return packet_path


__all__ = [
    "AttemptRecord",
    "EscalationError",
    "RunState",
    "load_run_state",
    "run_dir_for",
    "sanitize_text",
    "save_run_state",
    "write_escalation_packet",
]
