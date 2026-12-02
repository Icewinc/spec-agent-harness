"""Deterministic gate command runner and error-signature normalization."""

from __future__ import annotations

import hashlib
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from spec_agent_harness.domain.spec import TaskSpec

_OUTPUT_EXCERPT_LIMIT = 8_000
_ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|[@-Z\\-_])")
_ISO_TIMESTAMP_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"
)
_DURATION_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:seconds?|secs?|ms|µs|us|ns|s)\b",
    re.IGNORECASE,
)
_SEPARATOR_RE = re.compile(r"[-=_*~#]{3,}")


@dataclass(frozen=True)
class GateResult:
    """Outcome of one executed gate command."""

    command: str
    exit_code: int | None
    timed_out: bool
    duration_seconds: float
    stdout_excerpt: str
    stderr_excerpt: str
    error_signature: str

    @property
    def passed(self) -> bool:
        return not self.timed_out and self.exit_code == 0

    def to_dict(self) -> dict[str, object]:
        return {
            "command": self.command,
            "exit_code": self.exit_code,
            "timed_out": self.timed_out,
            "duration_seconds": self.duration_seconds,
            "stdout_excerpt": self.stdout_excerpt,
            "stderr_excerpt": self.stderr_excerpt,
            "error_signature": self.error_signature,
            "passed": self.passed,
        }


@dataclass(frozen=True)
class GateReport:
    """Structured result of one ``harness check`` run."""

    task_id: str
    tier: int
    base_commit: str
    changed_files: tuple[str, ...]
    scope_violations: tuple[str, ...]
    scope_error: str | None
    gates: tuple[GateResult, ...]

    @property
    def passed(self) -> bool:
        return (
            self.scope_error is None
            and not self.scope_violations
            and all(gate.passed for gate in self.gates)
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "task_id": self.task_id,
            "tier": self.tier,
            "base_commit": self.base_commit,
            "changed_files": list(self.changed_files),
            "scope_violations": list(self.scope_violations),
            "scope_error": self.scope_error,
            "gates": [gate.to_dict() for gate in self.gates],
            "passed": self.passed,
        }


def truncate_output(text: str, limit: int = _OUTPUT_EXCERPT_LIMIT) -> str:
    """Keep both ends of a long output so diagnostics remain visible."""
    if limit <= 0:
        raise ValueError("limit must be positive")
    if len(text) <= limit:
        return text
    half = max(1, limit // 2)
    return f"{text[:half]}\n...[truncated]...\n{text[-half:]}"


def _as_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _combine_output(stdout: str, stderr: str) -> str:
    if stdout and stderr:
        return f"{stdout}\n{stderr}"
    return stdout or stderr


def _path_prefixes(repo_root: Path) -> tuple[str, ...]:
    temp_dir = tempfile.gettempdir()
    prefixes = {
        str(repo_root),
        str(repo_root.resolve()),
        temp_dir,
        str(Path(temp_dir).resolve()),
        "/tmp",
        "/private/tmp",
    }
    return tuple(
        sorted((prefix for prefix in prefixes if prefix), key=len, reverse=True)
    )


def normalize_error_signature(
    command: str,
    exit_code: int | None,
    combined_output: str,
    repo_root: Path,
) -> str:
    """Hash the first five normalized diagnostic lines of a gate output."""
    text = _ANSI_RE.sub("", combined_output)
    for prefix in _path_prefixes(repo_root):
        text = text.replace(prefix, "<REPO>")
    text = _ISO_TIMESTAMP_RE.sub("<TIME>", text)
    text = _DURATION_RE.sub("<TIME>", text)

    lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or _SEPARATOR_RE.fullmatch(line):
            continue
        lines.append(line)
        if len(lines) == 5:
            break

    exit_label = "timeout" if exit_code is None else str(exit_code)
    payload = "\n".join([command, exit_label, *lines])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def run_gate_command(command: str, repo_root: Path, timeout_seconds: int) -> GateResult:
    """Run one gate command in ``repo_root`` and capture a structured result."""
    started = time.perf_counter()
    try:
        completed = subprocess.run(
            command,
            shell=True,
            cwd=repo_root,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
        )
        stdout = completed.stdout
        stderr = completed.stderr
        exit_code: int | None = completed.returncode
        timed_out = False
    except subprocess.TimeoutExpired as exc:
        stdout = _as_text(exc.stdout)
        stderr = _as_text(exc.stderr)
        exit_code = None
        timed_out = True
    except OSError as exc:
        stdout = ""
        stderr = f"failed to execute command: {exc}"
        exit_code = None
        timed_out = False

    duration = round(time.perf_counter() - started, 3)
    combined = _combine_output(stdout, stderr)
    return GateResult(
        command=command,
        exit_code=exit_code,
        timed_out=timed_out,
        duration_seconds=duration,
        stdout_excerpt=truncate_output(stdout),
        stderr_excerpt=truncate_output(stderr),
        error_signature=normalize_error_signature(
            command,
            exit_code,
            truncate_output(combined),
            repo_root,
        ),
    )


def run_gate_commands(spec: TaskSpec, repo_root: Path) -> tuple[GateResult, ...]:
    """Run every gate command of ``spec`` sequentially."""
    return tuple(
        run_gate_command(command, repo_root, spec.gate_timeout_seconds)
        for command in spec.gate_commands
    )


__all__ = [
    "GateReport",
    "GateResult",
    "normalize_error_signature",
    "run_gate_command",
    "run_gate_commands",
    "truncate_output",
]
