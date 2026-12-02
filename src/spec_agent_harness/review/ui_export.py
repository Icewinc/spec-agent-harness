"""Export sanitized run states into the static console bundle schema."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from spec_agent_harness.domain.spec import SpecParseError, parse_task_spec
from spec_agent_harness.review.escalation import (
    EscalationError,
    load_run_state,
    sanitize_text,
)

SCHEMA_VERSION = "1.0"
DEFAULT_DOMAIN_TAG = "software-engineering"
FROZEN_SPEC_FILENAME = "spec.md"

_STATE_FILE = "state.json"
_META_FILE = "meta.json"
_REVIEW_PACK_FILE = "review_pack.md"
_ESCALATION_PACKET_FILE = "escalation_packet.md"

_LOCAL_PATH_PATTERNS = (
    re.compile(r"/Users/"),
    re.compile(r"/home/"),
    re.compile(r"/private/var/folders/"),
    re.compile(r"[A-Za-z]:[\\/]Users[\\/]"),
)


class ExportError(RuntimeError):
    """Raised when a UI bundle cannot be produced or would leak local paths."""


def _read_optional_text(path: Path) -> str | None:
    if not path.exists():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ExportError(f"cannot read {path}: {exc}") from exc


def _load_run_meta(run_dir: Path) -> dict[str, str]:
    raw = _read_optional_text(run_dir / _META_FILE)
    if raw is None:
        return {}
    try:
        data: Any = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ExportError(f"invalid {_META_FILE} in {run_dir}: {exc}") from exc
    if not isinstance(data, dict):
        raise ExportError(f"{_META_FILE} must be a JSON object in {run_dir}")

    meta: dict[str, str] = {}
    for key in ("domain_tag", "scenario_title"):
        value = data.get(key)
        if value is None:
            continue
        if not isinstance(value, str) or not value.strip():
            raise ExportError(
                f"{_META_FILE} field {key!r} must be a non-empty string in {run_dir}"
            )
        meta[key] = value.strip()
    return meta


def _iter_run_dirs(runs_root: Path) -> list[Path]:
    if not runs_root.is_dir():
        return []
    try:
        return sorted(
            (entry for entry in runs_root.iterdir() if entry.is_dir()),
            key=lambda entry: entry.name,
        )
    except OSError as exc:
        raise ExportError(f"cannot list {runs_root}: {exc}") from exc


def _export_run(
    run_dir: Path,
    repo_root: Path,
    default_domain_tag: str,
) -> dict[str, object] | None:
    try:
        state = load_run_state(run_dir)
    except EscalationError as exc:
        raise ExportError(str(exc)) from exc
    if state is None:
        return None

    spec_raw = _read_optional_text(run_dir / FROZEN_SPEC_FILENAME) or ""
    scenario_title = state.task_id
    allowed_files: list[str] = []
    forbidden_actions: list[str] = []
    if spec_raw:
        try:
            spec = parse_task_spec(spec_raw)
        except SpecParseError as exc:
            raise ExportError(f"invalid frozen spec in {run_dir}: {exc}") from exc
        scenario_title = spec.title
        allowed_files = list(spec.allowed_files)
        forbidden_actions = list(spec.forbidden_actions)

    meta = _load_run_meta(run_dir)
    review_pack = _read_optional_text(run_dir / _REVIEW_PACK_FILE)
    escalation_packet = _read_optional_text(run_dir / _ESCALATION_PACKET_FILE)

    return {
        "task_id": state.task_id,
        "domain_tag": meta.get("domain_tag", default_domain_tag),
        "scenario_title": sanitize_text(
            meta.get("scenario_title", scenario_title), repo_root
        ),
        "tier": state.tier,
        "final_state": state.machine.state.value,
        "last_attempt_passed": state.last_attempt_passed,
        "base_commit": state.base_commit,
        "allowed_files": allowed_files,
        "forbidden_actions": forbidden_actions,
        "fuse_reason": state.machine.fuse_reason,
        "attempts": [attempt.to_dict() for attempt in state.attempts],
        "spec_raw": sanitize_text(spec_raw, repo_root),
        "review_pack_md": (
            None if review_pack is None else sanitize_text(review_pack, repo_root)
        ),
        "escalation_packet_md": (
            None
            if escalation_packet is None
            else sanitize_text(escalation_packet, repo_root)
        ),
    }


def _infer_repo_root(runs_root: Path) -> Path:
    """Infer the repo root only for the canonical ``<repo>/.harness/runs`` layout.

    A custom ``--runs-dir`` may be arbitrarily shallow (e.g. ``/tmp/runs``), so
    blindly walking up two levels can land on ``/`` and turn path sanitizing into
    a whole-document corruption. Fall back to the current working directory.
    """
    resolved = runs_root.resolve()
    if resolved.name == "runs" and resolved.parent.name == ".harness":
        candidate = resolved.parent.parent
        if candidate != candidate.parent:
            return candidate
    return Path.cwd()


def _assert_no_local_paths(serialized: str) -> None:
    for pattern in _LOCAL_PATH_PATTERNS:
        if pattern.search(serialized):
            raise ExportError(
                f"refusing to export: found local path matching {pattern.pattern!r}"
            )


def build_runs_bundle(
    runs_root: Path,
    *,
    default_domain_tag: str = DEFAULT_DOMAIN_TAG,
    generated_at: str | None = None,
) -> dict[str, object]:
    """Collect every run under ``runs_root`` into a Schema v1.0 bundle."""
    default_domain_tag = default_domain_tag.strip() or DEFAULT_DOMAIN_TAG
    repo_root = _infer_repo_root(runs_root)

    runs: list[dict[str, object]] = []
    for run_dir in _iter_run_dirs(runs_root):
        exported = _export_run(run_dir, repo_root, default_domain_tag)
        if exported is not None:
            runs.append(exported)
    runs.sort(key=lambda run: str(run["task_id"]))

    bundle: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": generated_at or datetime.now(UTC).isoformat(),
        "runs": runs,
    }
    _assert_no_local_paths(json.dumps(bundle, ensure_ascii=False))
    return bundle


def write_runs_bundle(
    runs_root: Path,
    output: Path,
    *,
    default_domain_tag: str = DEFAULT_DOMAIN_TAG,
) -> Path:
    """Build the bundle and write it to ``output`` as UTF-8 JSON."""
    bundle = build_runs_bundle(runs_root, default_domain_tag=default_domain_tag)
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(bundle, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        raise ExportError(f"cannot write {output}: {exc}") from exc
    return output


__all__ = [
    "DEFAULT_DOMAIN_TAG",
    "FROZEN_SPEC_FILENAME",
    "SCHEMA_VERSION",
    "ExportError",
    "build_runs_bundle",
    "write_runs_bundle",
]
