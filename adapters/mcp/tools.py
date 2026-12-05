"""Controlled MCP tools wrapping the existing deterministic capabilities.

Every tool validates its arguments with a ``extra="forbid"`` Pydantic model and
returns a structured envelope instead of raising across the MCP boundary:

* success: ``{"ok": true, "tool": ..., "result": ...}``
* failure: ``{"ok": false, "tool": ..., "error": {"type": ..., "message": ...}}``

There is deliberately no SQL, URL, arbitrary command or free output-path
surface. ``harness_check`` runs only the ``gate_commands`` declared by the
TASK-SPEC it is given; output directories are confined to the repository root.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
)

from services.rd_gate.domain.assess import assess_inputs
from services.rd_gate.domain.esp32_panic import extract_errata_codes
from services.rd_gate.domain.gate import GateInput, decide
from services.rd_gate.domain.pin_to_pin import (
    check_pin_to_pin_changes,
    collect_bom_changes,
)
from services.rd_gate.retrieval.embedding import HashEmbedder
from services.rd_gate.retrieval.repository import (
    ChunkRecord,
    DocumentRecord,
    InMemoryChunkRepository,
)
from services.rd_gate.retrieval.search import RankedChunk
from services.rd_gate.seeds import load_seed_payload
from services.rd_gate.seeds.dvt import load_dvt_limits
from services.rd_gate.seeds.pin_to_pin import load_pin_to_pin_library
from services.rd_gate.tools.readonly import ReadOnlyTools
from spec_agent_harness.cli.main import _record_run
from spec_agent_harness.domain.spec import (
    SpecParseError,
    TaskSpec,
    parse_task_spec,
)
from spec_agent_harness.gates.runner import (
    GateReport,
    GateResult,
    run_gate_commands,
)
from spec_agent_harness.gates.scope_guard import (
    ScopeGuardError,
    ScopeViolation,
    check_scope,
)
from spec_agent_harness.review.escalation import (
    EscalationError,
    load_run_state,
    run_dir_for,
    sanitize_text,
)
from spec_agent_harness.review.sandwich_pack import (
    ReviewPackError,
    is_green_state,
    write_review_pack,
)
from spec_agent_harness.scout.context_pack import (
    ContextPackError,
    build_context_pack,
)

WORKSPACE_ROOT_ENV = "RD_GATE_MCP_REPO_ROOT"
_DEFAULT_CONTEXT_PACK = "context_pack.md"
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_LOCAL_ABSOLUTE_PATH_RE = re.compile(
    r"(?:/Users|/home|/private|/var|/tmp|/opt|/root|/etc|/srv|/mnt)/[^\s'\"]*"
    r"|\b[A-Za-z]:\\[^\s'\"]*"
)

NonBlankStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
JobType = Literal["esp32_panic", "smps_dvt_release"]

# Arguments accepted by each registered MCP tool. The MCP SDK drops unknown
# kwargs while validating a callable signature, so the server guard checks the
# raw request arguments against these sets before dispatch.
TOOL_ARGUMENT_FIELDS: dict[str, frozenset[str]] = {
    "search_controlled_docs": frozenset(
        {"target_component", "rev_version", "text", "limit"}
    ),
    "lookup_errata_by_code": frozenset({"code", "target_component"}),
    "verify_dvt_and_bom": frozenset(
        {"job_type", "target_component", "rev_version", "input_payload"}
    ),
    "harness_check": frozenset({"spec_path", "repo_root"}),
    "harness_scout": frozenset({"spec_path", "repo_root", "output_dir"}),
    "harness_pack_review": frozenset({"spec_path", "repo_root"}),
}


class ToolInputError(ValueError):
    """A rejected tool argument or path, carrying a stable error kind."""

    def __init__(self, message: str, *, kind: str = "invalid_argument") -> None:
        self.kind = kind
        super().__init__(message)


class SearchControlledDocsParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_component: NonBlankStr
    rev_version: NonBlankStr
    text: NonBlankStr
    limit: int = Field(default=5, ge=1, le=10)


class LookupErrataParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: NonBlankStr
    target_component: NonBlankStr


class VerifyDvtBomParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_type: JobType
    target_component: NonBlankStr
    rev_version: NonBlankStr
    input_payload: dict[str, Any] = Field(default_factory=dict)


class HarnessCheckParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spec_path: NonBlankStr
    repo_root: NonBlankStr


class HarnessScoutParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spec_path: NonBlankStr
    repo_root: NonBlankStr
    output_dir: NonBlankStr | None = None


class HarnessPackReviewParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spec_path: NonBlankStr
    repo_root: NonBlankStr


def _error(tool: str, kind: str, message: str) -> dict[str, Any]:
    return {"ok": False, "tool": tool, "error": {"type": kind, "message": message}}


def argument_error(tool: str, unknown: list[str]) -> dict[str, Any]:
    """Build the structured error returned for rejected raw MCP arguments."""
    return _error(
        tool,
        "invalid_arguments",
        "unknown argument(s) for " + tool + ": " + ", ".join(unknown),
    )


def _safe_message(exc: BaseException) -> str:
    """Remove local absolute paths from an error surfaced across MCP."""
    text = sanitize_text(str(exc), _configured_workspace_root())
    return _LOCAL_ABSOLUTE_PATH_RE.sub("<LOCAL_PATH>", text)


def _execute(
    tool: str,
    operation: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    try:
        return {"ok": True, "tool": tool, "result": operation()}
    except ValidationError as exc:
        return _error(tool, "invalid_arguments", _safe_message(exc))
    except ToolInputError as exc:
        return _error(tool, exc.kind, _safe_message(exc))
    except SpecParseError as exc:
        return _error(tool, "invalid_spec", _safe_message(exc))
    except (
        ScopeGuardError,
        ContextPackError,
        ReviewPackError,
        EscalationError,
    ) as exc:
        return _error(tool, "tool_error", _safe_message(exc))
    except OSError as exc:
        return _error(tool, "io_error", _safe_message(exc))
    except Exception as exc:  # noqa: BLE001 - the MCP boundary must not crash
        return _error(tool, "internal_error", _safe_message(exc))


def _configured_workspace_root() -> Path:
    raw = os.environ.get(WORKSPACE_ROOT_ENV)
    candidate = Path(raw).expanduser() if raw else Path.cwd()
    return candidate.resolve()


def _has_parent_reference(path: Path) -> bool:
    return any(part == ".." for part in path.parts)


def _validate_repo_root(raw: str) -> Path:
    candidate = Path(raw).expanduser()
    if _has_parent_reference(candidate):
        raise ToolInputError(
            "path traversal ('..') is not allowed for repo_root",
            kind="invalid_path",
        )
    workspace = _configured_workspace_root()
    resolved = (
        candidate.resolve()
        if candidate.is_absolute()
        else (workspace / candidate).resolve()
    )
    if not resolved.is_relative_to(workspace):
        raise ToolInputError(
            "repo_root is outside the configured workspace",
            kind="invalid_path",
        )
    if not resolved.is_dir():
        raise ToolInputError(
            "repo_root is not an existing directory", kind="invalid_path"
        )
    return resolved


def _validate_repo_file(raw: str, repo_root: Path) -> Path:
    candidate = Path(raw).expanduser()
    if _has_parent_reference(candidate):
        raise ToolInputError(
            f"path traversal ('..') is not allowed: {raw!r}",
            kind="invalid_path",
        )
    resolved = (
        candidate.resolve()
        if candidate.is_absolute()
        else (repo_root / candidate).resolve()
    )
    if not resolved.is_relative_to(repo_root):
        raise ToolInputError(
            f"path escapes repository root: {raw!r}", kind="invalid_path"
        )
    if not resolved.is_file():
        raise ToolInputError(f"file does not exist: {raw!r}", kind="invalid_path")
    return resolved


def _validate_output_dir(raw: str | None, repo_root: Path) -> Path:
    if raw is None:
        default = (repo_root / ".harness").resolve()
        if not default.is_relative_to(repo_root):
            raise ToolInputError(
                "default output directory escapes repository root",
                kind="invalid_path",
            )
        return default
    candidate = Path(raw).expanduser()
    if _has_parent_reference(candidate):
        raise ToolInputError(
            f"path traversal ('..') is not allowed: {raw!r}",
            kind="invalid_path",
        )
    resolved = (
        candidate.resolve()
        if candidate.is_absolute()
        else (repo_root / candidate).resolve()
    )
    if not resolved.is_relative_to(repo_root):
        raise ToolInputError(
            f"output directory escapes repository root: {raw!r}",
            kind="invalid_path",
        )
    if resolved.exists() and not resolved.is_dir():
        raise ToolInputError(
            f"output path is not a directory: {raw!r}", kind="invalid_path"
        )
    return resolved


def _relative(path: Path, repo_root: Path) -> str:
    return path.relative_to(repo_root).as_posix()


def _seed_repository() -> InMemoryChunkRepository:
    payload = load_seed_payload()
    embedder = HashEmbedder()
    documents = [
        DocumentRecord(
            doc_id=doc.doc_id,
            target_component=doc.target_component,
            doc_category=doc.doc_category,
            rev_version=doc.rev_version,
            effective_status=doc.effective_status,
        )
        for doc in payload.docs
    ]
    by_doc = {doc.doc_id: doc for doc in documents}
    chunks = [
        ChunkRecord(
            chunk_id=chunk.chunk_id,
            doc_id=chunk.doc_id,
            target_component=by_doc[chunk.doc_id].target_component,
            rev_version=by_doc[chunk.doc_id].rev_version,
            doc_category=by_doc[chunk.doc_id].doc_category,
            page_num=chunk.page_num,
            section_ref=chunk.section_ref,
            content=chunk.content,
            embedding=embedder.embed_one(chunk.content),
        )
        for chunk in payload.chunks
    ]
    return InMemoryChunkRepository(documents=documents, chunks=chunks)


def _readonly_tools() -> ReadOnlyTools:
    return ReadOnlyTools(
        repository=_seed_repository(),
        job_history=[],
        embedder=HashEmbedder(),
    )


def _known_errata_codes(
    repository: InMemoryChunkRepository,
    target_component: str,
) -> set[str]:
    codes: set[str] = set()
    for rev_version in repository.active_revisions(target_component=target_component):
        for _, chunk in repository.fetch_candidates(
            target_component=target_component, rev_version=rev_version
        ):
            codes.update(extract_errata_codes(chunk.section_ref))
    return codes


def _load_spec(spec_path: Path) -> tuple[str, TaskSpec]:
    raw = spec_path.read_text(encoding="utf-8")
    return raw, parse_task_spec(raw)


def _gate_summary(gate: GateResult) -> dict[str, Any]:
    return {
        "command": gate.command,
        "passed": gate.passed,
        "exit_code": gate.exit_code,
        "timed_out": gate.timed_out,
        "duration_seconds": gate.duration_seconds,
        "error_signature": gate.error_signature,
    }


def search_controlled_docs(
    target_component: str,
    rev_version: str,
    text: str,
    limit: int = 5,
) -> dict[str, Any]:
    """Search active controlled documents for one component/revision."""

    def run() -> dict[str, Any]:
        params = SearchControlledDocsParams(
            target_component=target_component,
            rev_version=rev_version,
            text=text,
            limit=limit,
        )
        hits = _readonly_tools().search_controlled_docs(
            target_component=params.target_component,
            rev_version=params.rev_version,
            text=params.text,
            limit=params.limit,
        )
        return {"count": len(hits), "hits": [hit.model_dump() for hit in hits]}

    return _execute("search_controlled_docs", run)


def lookup_errata_by_code(
    code: str,
    target_component: str,
) -> dict[str, Any]:
    """Return active errata entries whose section reference names ``code``."""

    def run() -> dict[str, Any]:
        params = LookupErrataParams(
            code=code,
            target_component=target_component,
        )
        hits = _readonly_tools().lookup_errata_by_code(
            params.code,
            target_component=params.target_component,
        )
        return {"count": len(hits), "hits": [hit.model_dump() for hit in hits]}

    return _execute("lookup_errata_by_code", run)


def verify_dvt_and_bom(
    job_type: JobType,
    target_component: str,
    rev_version: str,
    input_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run DVT/BOM/Pin-to-Pin rules and the tri-state gate without a model."""

    def run() -> dict[str, Any]:
        params = VerifyDvtBomParams(
            job_type=job_type,
            target_component=target_component,
            rev_version=rev_version,
            input_payload=input_payload if input_payload is not None else {},
        )
        payload = params.input_payload
        release_action = payload.get("release_action", False)
        if not isinstance(release_action, bool):
            raise ToolInputError(
                "input_payload.release_action must be a boolean",
                kind="invalid_arguments",
            )
        assessment = assess_inputs(
            params.job_type,
            payload,
            load_dvt_limits(),
        )
        rule_hits = list(assessment.rule_hits)
        if params.job_type == "smps_dvt_release":
            rule_hits.extend(
                check_pin_to_pin_changes(
                    collect_bom_changes(payload),
                    load_pin_to_pin_library(),
                )
            )

        repository = _seed_repository()
        active_revisions = repository.active_revisions(
            target_component=params.target_component
        )
        has_active_document = params.rev_version in active_revisions
        evidence: list[RankedChunk] = []
        if has_active_document and assessment.query_text.strip():
            evidence = _readonly_tools().search_controlled_docs(
                target_component=params.target_component,
                rev_version=params.rev_version,
                text=assessment.query_text,
                limit=10,
            )

        unknown_codes: list[str] = []
        if params.job_type == "esp32_panic":
            known = _known_errata_codes(repository, params.target_component)
            raw_log = str(payload.get("raw_log", ""))
            unknown_codes = [
                code for code in extract_errata_codes(raw_log) if code not in known
            ]

        hard_hits = [hit for hit in rule_hits if hit.severity == "hard"]
        decision = decide(
            GateInput(
                rule_hits=rule_hits,
                evidence_count=len(evidence),
                has_page_anchors=bool(evidence)
                and all(hit.page_num > 0 for hit in evidence),
                has_active_document=has_active_document,
                parse_incomplete=assessment.parse_incomplete,
                release_action=release_action,
                fast_path_available=bool(hard_hits),
                unknown_errata_codes=unknown_codes,
                synthesis_degraded=False,
            )
        )
        return {
            "decision": decision.decision.value,
            "rule_hits": [hit.model_dump() for hit in rule_hits],
            "parse_incomplete": assessment.parse_incomplete,
            "reasons": decision.reasons,
            "evidence_count": len(evidence),
        }

    return _execute("verify_dvt_and_bom", run)


def harness_check(spec_path: str, repo_root: str) -> dict[str, Any]:
    """Check scope and run only the gate commands declared by a TASK-SPEC."""

    def run() -> dict[str, Any]:
        params = HarnessCheckParams(spec_path=spec_path, repo_root=repo_root)
        root = _validate_repo_root(params.repo_root)
        path = _validate_repo_file(params.spec_path, root)
        raw, spec = _load_spec(path)

        # Validate the run-state destination before any gate command can run:
        # an unsafe or symlinked .harness path must not cause gate side effects.
        runs_root = (root / ".harness" / "runs").resolve()
        if not runs_root.is_relative_to(root):
            raise ToolInputError(
                "run state directory escapes repository root",
                kind="invalid_path",
            )
        record_dir = run_dir_for(root, spec.task_id).resolve()
        if not record_dir.is_relative_to(runs_root):
            raise ToolInputError(
                "run state directory escapes .harness/runs",
                kind="invalid_path",
            )

        try:
            scope = check_scope(root, spec)
        except ScopeViolation as exc:
            report = GateReport(
                task_id=spec.task_id,
                tier=spec.tier,
                base_commit=spec.base_commit,
                changed_files=exc.changed_files,
                scope_violations=exc.violations,
                scope_error=None,
                gates=(),
            )
        except ScopeGuardError as exc:
            report = GateReport(
                task_id=spec.task_id,
                tier=spec.tier,
                base_commit=spec.base_commit,
                changed_files=(),
                scope_violations=(),
                scope_error=_safe_message(exc),
                gates=(),
            )
        else:
            gates = run_gate_commands(spec, root)
            report = GateReport(
                task_id=spec.task_id,
                tier=spec.tier,
                base_commit=scope.base_commit,
                changed_files=scope.changed_files,
                scope_violations=(),
                scope_error=None,
                gates=gates,
            )

        # Same run-state path as the Core ``harness check`` CLI, so a later
        # ``harness_pack_review`` call can consume the recorded attempt.
        # ``_record_run`` is a Core private helper; if its signature changes,
        # this adapter must be updated in lockstep.
        _record_run(root, raw, spec, report)
        return {
            "task_id": report.task_id,
            "passed": report.passed,
            "base_commit": report.base_commit,
            "changed_files": list(report.changed_files),
            "scope_violations": list(report.scope_violations),
            "scope_error": report.scope_error,
            "gates": [_gate_summary(gate) for gate in report.gates],
        }

    return _execute("harness_check", run)


def harness_scout(
    spec_path: str,
    repo_root: str,
    output_dir: str | None = None,
) -> dict[str, Any]:
    """Build a context pack inside the repository and return its relative path."""

    def run() -> dict[str, Any]:
        params = HarnessScoutParams(
            spec_path=spec_path,
            repo_root=repo_root,
            output_dir=output_dir,
        )
        root = _validate_repo_root(params.repo_root)
        path = _validate_repo_file(params.spec_path, root)
        _, spec = _load_spec(path)

        paths = [path]
        for allowed in spec.allowed_files:
            candidate = root / allowed
            if candidate.exists():
                paths.append(candidate)
        pack = build_context_pack(paths, repo_root=root)

        output = _validate_output_dir(params.output_dir, root)
        output.mkdir(parents=True, exist_ok=True)
        output_path = (output / _DEFAULT_CONTEXT_PACK).resolve()
        if not output_path.is_relative_to(root):
            raise ToolInputError(
                "output file escapes repository root", kind="invalid_path"
            )
        output_path.write_text(pack, encoding="utf-8")
        return {
            "path": _relative(output_path, root),
            "chars": len(pack),
            "task_id": spec.task_id,
        }

    return _execute("harness_scout", run)


def harness_pack_review(spec_path: str, repo_root: str) -> dict[str, Any]:
    """Build the sandwich review pack for an existing green gate run."""

    def run() -> dict[str, Any]:
        params = HarnessPackReviewParams(
            spec_path=spec_path,
            repo_root=repo_root,
        )
        root = _validate_repo_root(params.repo_root)
        path = _validate_repo_file(params.spec_path, root)
        raw, spec = _load_spec(path)

        runs_root = (root / ".harness" / "runs").resolve()
        if not runs_root.is_relative_to(root):
            raise ToolInputError(
                "run directory root escapes repository root",
                kind="invalid_path",
            )
        run_dir = run_dir_for(root, spec.task_id).resolve()
        if not run_dir.is_relative_to(runs_root):
            raise ToolInputError(
                "run directory escapes .harness/runs",
                kind="invalid_path",
            )
        state_path = (run_dir / "state.json").resolve()
        if not state_path.is_relative_to(runs_root):
            raise ToolInputError("run state escapes .harness/runs", kind="invalid_path")

        state = load_run_state(run_dir)
        if state is None:
            raise ToolInputError(
                "no run state; run harness check first", kind="tool_error"
            )
        if state.task_id != spec.task_id:
            raise ToolInputError(
                "run state task_id does not match the TASK-SPEC",
                kind="invalid_run_state",
            )
        if not _SHA_RE.fullmatch(state.base_commit):
            raise ToolInputError(
                "run state base_commit must be a full 40-character SHA",
                kind="invalid_run_state",
            )
        if not is_green_state(state):
            raise ToolInputError("last gate report is not green", kind="tool_error")

        pack_path = (run_dir / "review_pack.md").resolve()
        if not pack_path.is_relative_to(runs_root):
            raise ToolInputError(
                "review pack path escapes .harness/runs",
                kind="invalid_path",
            )
        written = write_review_pack(root, raw, spec, state).resolve()
        if not written.is_relative_to(runs_root):
            raise ToolInputError(
                "review pack escaped .harness/runs", kind="invalid_path"
            )
        return {
            "task_id": spec.task_id,
            "path": _relative(written, root),
            "passed": True,
        }

    return _execute("harness_pack_review", run)


__all__ = [
    "HarnessCheckParams",
    "HarnessPackReviewParams",
    "HarnessScoutParams",
    "LookupErrataParams",
    "SearchControlledDocsParams",
    "VerifyDvtBomParams",
    "harness_check",
    "harness_pack_review",
    "harness_scout",
    "lookup_errata_by_code",
    "search_controlled_docs",
    "verify_dvt_and_bom",
]
