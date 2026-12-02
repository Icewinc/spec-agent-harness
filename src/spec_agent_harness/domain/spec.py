"""Task spec contract model and pure frontmatter parser."""

from __future__ import annotations

import posixpath
import re
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator


class SpecParseError(ValueError):
    """Raised when a TASK-SPEC cannot be parsed or validated."""


_FRONTMATTER_RE = re.compile(
    r"\A---[ \t]*\n(?P<body>.*?)\n---[ \t]*(?:\n|\Z)",
    re.DOTALL,
)
_WINDOWS_ABSOLUTE_RE = re.compile(r"\A[A-Za-z]:/")


def normalize_repo_path(raw_path: str) -> str:
    """Normalize a path to a repository-relative POSIX path.

    Raises:
        SpecParseError: If the path is empty, absolute, or escapes the repository.
    """
    candidate = raw_path.strip()
    if not candidate:
        raise SpecParseError(f"path must not be empty: {raw_path!r}")

    candidate = candidate.replace("\\", "/")
    if candidate.startswith("/") or _WINDOWS_ABSOLUTE_RE.match(candidate):
        raise SpecParseError(f"absolute paths are not allowed: {raw_path!r}")

    normalized = posixpath.normpath(candidate)
    if normalized in {".", ""}:
        raise SpecParseError(f"path must reference a file: {raw_path!r}")
    if normalized == ".." or normalized.startswith("../"):
        raise SpecParseError(f"path escapes repository root: {raw_path!r}")
    return normalized


class TaskSpec(BaseModel):
    """Validated, machine-checkable contract for one atomic task."""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    tier: Literal[1, 2, 3]
    base_commit: str = Field(min_length=1)
    allowed_files: list[str] = Field(min_length=1)
    forbidden_actions: list[str] = Field(default_factory=list)
    gate_commands: list[str] = Field(min_length=1)
    max_mechanical_retries: int = Field(default=2, ge=0)
    gate_timeout_seconds: int = Field(default=300, gt=0)

    @field_validator("task_id", "title", "base_commit")
    @classmethod
    def _require_non_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped

    @field_validator("allowed_files")
    @classmethod
    def _normalize_allowed_files(cls, raw_paths: list[str]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for raw_path in raw_paths:
            path = normalize_repo_path(raw_path)
            if path not in seen:
                normalized.append(path)
                seen.add(path)
        return normalized

    @field_validator("gate_commands")
    @classmethod
    def _validate_gate_commands(cls, commands: list[str]) -> list[str]:
        cleaned: list[str] = []
        for command in commands:
            stripped = command.strip()
            if not stripped:
                raise ValueError("gate commands must not be blank")
            cleaned.append(stripped)
        return cleaned


def _extract_frontmatter(raw_markdown: str) -> str:
    text = raw_markdown.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    match = _FRONTMATTER_RE.match(text)
    if match is None:
        raise SpecParseError("missing YAML frontmatter")
    return match.group("body")


def _load_frontmatter(frontmatter: str) -> dict[str, Any]:
    try:
        loaded = yaml.safe_load(frontmatter)
    except yaml.YAMLError as exc:
        raise SpecParseError(f"invalid YAML frontmatter: {exc}") from exc

    if not isinstance(loaded, dict):
        raise SpecParseError("frontmatter must be a YAML mapping")

    mapping: dict[str, Any] = {}
    for key, value in loaded.items():
        if not isinstance(key, str):
            raise SpecParseError(f"frontmatter keys must be strings, got {key!r}")
        mapping[key] = value
    return mapping


def parse_task_spec(raw_markdown: str) -> TaskSpec:
    """Parse a TASK-SPEC Markdown document into a validated TaskSpec.

    Raises:
        SpecParseError: If the frontmatter is missing, malformed, or invalid.
    """
    frontmatter = _extract_frontmatter(raw_markdown)
    data = _load_frontmatter(frontmatter)
    try:
        return TaskSpec.model_validate(data)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or '<root>'}: {error['msg']}"
            for error in exc.errors()
        )
        raise SpecParseError(f"invalid task spec: {details}") from exc


__all__ = [
    "SpecParseError",
    "TaskSpec",
    "normalize_repo_path",
    "parse_task_spec",
]
