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
)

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


def _report_for_invalid_scope(spec: TaskSpec, error: ScopeViolation) -> GateReport:
    return GateReport(
        task_id=spec.task_id,
        tier=spec.tier,
        base_commit=spec.base_commit,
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

    try:
        scope = check_scope(repo_root, spec)
    except ScopeViolation as exc:
        _print_report(_report_for_invalid_scope(spec, exc))
        raise typer.Exit(code=1) from exc
    except ScopeGuardError as exc:
        _print_report(_report_for_scope_error(spec, exc))
        raise typer.Exit(code=2) from exc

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
    _print_report(report)
    raise typer.Exit(code=0 if report.passed else 1)
