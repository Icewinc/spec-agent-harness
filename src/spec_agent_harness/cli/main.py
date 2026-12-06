"""Command-line entry point for the harness."""

from pathlib import Path
from typing import Annotated

import typer

from spec_agent_harness.domain.spec import SpecParseError, TaskSpec, parse_task_spec
from spec_agent_harness.gates.runner import GateReport, run_gate_commands
from spec_agent_harness.gates.scope_guard import (
    ScopeGuardError,
    ScopeViolation,
    check_scope,
    resolve_base_commit,
)
from spec_agent_harness.review.escalation import (
    EscalationError,
    load_run_state,
    run_dir_for,
)
from spec_agent_harness.review.run_state import record_run
from spec_agent_harness.review.sandwich_pack import (
    ReviewPackError,
    is_green_state,
    write_review_pack,
)
from spec_agent_harness.review.ui_export import (
    DEFAULT_DOMAIN_TAG,
    ExportError,
    write_runs_bundle,
)
from spec_agent_harness.scout.context_pack import (
    ContextPackError,
    build_context_pack,
)

DEFAULT_CONTEXT_PACK_OUTPUT = Path("context_pack.md")
DEFAULT_CONTEXT_PACK_MAX_CHARS = 12_000
DEFAULT_RUNS_DIR = Path(".harness/runs")
DEFAULT_UI_BUNDLE_OUTPUT = Path("runs_bundle.json")

app = typer.Typer(no_args_is_help=True)


@app.callback()
def main() -> None:
    """Spec-driven agent harness."""


def _print_report(report: GateReport) -> None:
    typer.echo(f"TASK {report.task_id} (Tier {report.tier})")
    typer.echo(f"BASE {report.base_commit}")
    if report.scope_error is not None:
        typer.echo(f"SCOPE ERROR: {report.scope_error}")
    elif report.scope_violations:
        typer.echo("SCOPE FAIL")
        for path in report.scope_violations:
            typer.echo(f"  out of scope: {path}")
    else:
        typer.echo(f"SCOPE PASS ({len(report.changed_files)} changed files)")

    for gate in report.gates:
        status = "PASS" if gate.passed else "FAIL"
        detail = "timeout" if gate.timed_out else f"exit {gate.exit_code}"
        typer.echo(
            f"GATE {status} [{gate.duration_seconds:.2f}s] {gate.command} ({detail})"
        )
        if not gate.passed:
            typer.echo(f"  signature: {gate.error_signature}")
            diagnostics = (
                gate.stderr_excerpt.splitlines() or gate.stdout_excerpt.splitlines()
            )
            for line in diagnostics[:5]:
                typer.echo(f"  {line}")

    typer.echo(f"RESULT: {'PASS' if report.passed else 'FAIL'}")


def _report_for_invalid_scope(
    spec: TaskSpec,
    error: ScopeViolation,
    base_commit: str,
) -> GateReport:
    return GateReport(
        task_id=spec.task_id,
        tier=spec.tier,
        base_commit=base_commit,
        changed_files=error.changed_files,
        scope_violations=error.violations,
        scope_error=None,
        gates=(),
    )


def _report_for_scope_error(spec: TaskSpec, error: ScopeGuardError) -> GateReport:
    return GateReport(
        task_id=spec.task_id,
        tier=spec.tier,
        base_commit=spec.base_commit,
        changed_files=(),
        scope_violations=(),
        scope_error=str(error),
        gates=(),
    )


def _load_spec(spec_path: Path) -> tuple[str, TaskSpec]:
    try:
        raw = spec_path.read_text(encoding="utf-8")
    except OSError as exc:
        typer.echo(f"SPEC ERROR: cannot read {spec_path}: {exc}")
        raise typer.Exit(code=2) from exc

    try:
        spec = parse_task_spec(raw)
    except SpecParseError as exc:
        typer.echo(f"SPEC INVALID: {exc}")
        raise typer.Exit(code=2) from exc

    return raw, spec


@app.command()
def check(
    spec_path: Annotated[
        Path,
        typer.Argument(
            exists=True,
            dir_okay=False,
            readable=True,
            help="Path to a TASK-SPEC Markdown file.",
        ),
    ],
) -> None:
    """Validate a TASK-SPEC, enforce scope, and run its gate commands."""
    repo_root = Path.cwd()
    raw, spec = _load_spec(spec_path)

    report: GateReport
    try:
        scope = check_scope(repo_root, spec)
    except ScopeViolation as exc:
        try:
            base_sha = resolve_base_commit(repo_root, spec.base_commit)
        except ScopeGuardError:
            base_sha = spec.base_commit
        report = _report_for_invalid_scope(spec, exc, base_sha)
    except ScopeGuardError as exc:
        report = _report_for_scope_error(spec, exc)
    else:
        gates = run_gate_commands(spec, repo_root)
        report = GateReport(
            task_id=spec.task_id,
            tier=spec.tier,
            base_commit=scope.base_commit,
            changed_files=scope.changed_files,
            scope_violations=(),
            scope_error=None,
            gates=gates,
        )

    packet_path: Path | None = None
    try:
        packet_path = record_run(repo_root, raw, spec, report)
    except EscalationError as exc:
        typer.echo(f"RUN STATE ERROR: {exc}")

    _print_report(report)
    if packet_path is not None:
        typer.echo(f"ESCALATION: {packet_path}")
    if report.scope_error is not None:
        raise typer.Exit(code=2)
    raise typer.Exit(code=0 if report.passed else 1)


@app.command()
def scout(
    paths: Annotated[
        list[Path],
        typer.Argument(
            exists=True,
            readable=True,
            help="Files or directories to include in the context pack.",
        ),
    ],
    output: Annotated[
        Path,
        typer.Option(
            "--output",
            "-o",
            help="Output Markdown file path.",
        ),
    ] = DEFAULT_CONTEXT_PACK_OUTPUT,
    max_chars: Annotated[
        int,
        typer.Option(
            "--max-chars",
            help="Maximum character count for the generated context pack.",
        ),
    ] = DEFAULT_CONTEXT_PACK_MAX_CHARS,
) -> None:
    """Build an AST-level Markdown context pack for the given paths."""
    repo_root = Path.cwd()
    try:
        pack = build_context_pack(paths, repo_root=repo_root, max_chars=max_chars)
    except ContextPackError as exc:
        typer.echo(f"CONTEXT PACK ERROR: {exc}")
        raise typer.Exit(code=2) from exc

    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(pack, encoding="utf-8")
    except OSError as exc:
        typer.echo(f"CONTEXT PACK ERROR: cannot write {output}: {exc}")
        raise typer.Exit(code=2) from exc

    typer.echo(f"CONTEXT PACK: {output} ({len(pack)} chars)")


@app.command("pack-review")
def pack_review(
    spec_path: Annotated[
        Path,
        typer.Argument(
            exists=True,
            dir_okay=False,
            readable=True,
            help="Path to a TASK-SPEC Markdown file.",
        ),
    ],
) -> None:
    """Build a sandwich review pack for a passing TASK-SPEC run."""
    repo_root = Path.cwd()
    raw, spec = _load_spec(spec_path)

    try:
        run_dir = run_dir_for(repo_root, spec.task_id)
        state = load_run_state(run_dir)
    except EscalationError as exc:
        typer.echo(f"REVIEW PACK ERROR: {exc}")
        raise typer.Exit(code=2) from exc

    if state is None:
        typer.echo("REVIEW PACK ERROR: no run state; run harness check first")
        raise typer.Exit(code=2)

    if not is_green_state(state):
        typer.echo("REVIEW PACK ERROR: last gate report is not green")
        raise typer.Exit(code=1)

    try:
        pack_path = write_review_pack(repo_root, raw, spec, state)
    except ReviewPackError as exc:
        typer.echo(f"REVIEW PACK ERROR: {exc}")
        raise typer.Exit(code=2) from exc

    typer.echo(f"REVIEW PACK: {pack_path}")


@app.command("export-ui")
def export_ui(
    runs_dir: Annotated[
        Path,
        typer.Option(
            "--runs-dir",
            help="Directory containing harness run directories.",
        ),
    ] = DEFAULT_RUNS_DIR,
    output: Annotated[
        Path,
        typer.Option(
            "--output",
            "-o",
            help="Output runs_bundle.json path.",
        ),
    ] = DEFAULT_UI_BUNDLE_OUTPUT,
    domain_tag: Annotated[
        str,
        typer.Option(
            "--domain-tag",
            help="Default domain tag for runs without meta.json.",
        ),
    ] = DEFAULT_DOMAIN_TAG,
) -> None:
    """Export sanitized run states as a runs_bundle.json for the static console."""
    try:
        bundle_path = write_runs_bundle(
            runs_dir,
            output,
            default_domain_tag=domain_tag,
        )
    except ExportError as exc:
        typer.echo(f"EXPORT ERROR: {exc}")
        raise typer.Exit(code=2) from exc

    typer.echo(f"UI BUNDLE: {bundle_path}")
