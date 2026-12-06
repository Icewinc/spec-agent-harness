"""Shared run-state persistence for ``harness check`` and MCP adapters."""

from __future__ import annotations

from pathlib import Path

from spec_agent_harness.domain.spec import TaskSpec
from spec_agent_harness.domain.state_machine import (
    FailureKind,
    TaskState,
    TaskStateMachine,
)
from spec_agent_harness.gates.runner import GateReport
from spec_agent_harness.review.escalation import (
    AttemptRecord,
    EscalationError,
    RunState,
    load_run_state,
    run_dir_for,
    save_run_state,
    write_escalation_packet,
)
from spec_agent_harness.review.ui_export import FROZEN_SPEC_FILENAME


def _machine_for_attempt(
    previous: RunState | None,
    spec: TaskSpec,
) -> TaskStateMachine:
    if (
        previous is not None
        and previous.machine.state is TaskState.PHASE_3_EXECUTE
        and not previous.last_attempt_passed
        and previous.machine.tier == spec.tier
        and previous.machine.max_mechanical_retries == spec.max_mechanical_retries
    ):
        return previous.machine

    machine = TaskStateMachine(
        tier=spec.tier,
        max_mechanical_retries=spec.max_mechanical_retries,
    )
    machine.start_scout()
    machine.scout_succeeded()
    machine.freeze_spec(approved=True)
    machine.start_execution()
    return machine


def record_run(
    repo_root: Path,
    raw_spec: str,
    spec: TaskSpec,
    report: GateReport,
) -> Path | None:
    """Persist one ``harness check`` attempt and write an escalation packet if fused."""
    run_dir = run_dir_for(repo_root, spec.task_id)
    previous = load_run_state(run_dir)
    machine = _machine_for_attempt(previous, spec)

    failure_signature: str | None = None
    if report.scope_error is None:
        if report.scope_violations:
            machine.record_failure(FailureKind.HARD_RED_LINE)
        elif not report.passed:
            failed_gates = [gate for gate in report.gates if not gate.passed]
            if failed_gates:
                failure_signature = failed_gates[0].error_signature
                machine.record_failure(FailureKind.MECHANICAL, failure_signature)
        else:
            machine.execution_succeeded()

    status = "PASS" if report.passed else "FAIL"
    if machine.state is TaskState.FUSE_BLOWN:
        status = "FUSE_BLOWN"
    attempt = AttemptRecord.from_report(
        number=(len(previous.attempts) + 1) if previous is not None else 1,
        status=status,
        report=report,
        repo_root=repo_root,
        failure_signature=failure_signature,
    )
    attempts = [*previous.attempts, attempt] if previous is not None else [attempt]
    run_state = RunState(
        task_id=spec.task_id,
        tier=spec.tier,
        base_commit=report.base_commit,
        machine=machine,
        attempts=attempts,
        last_attempt_passed=report.passed,
    )
    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / FROZEN_SPEC_FILENAME).write_text(raw_spec, encoding="utf-8")
    except OSError as exc:
        raise EscalationError(f"cannot save frozen spec: {exc}") from exc
    save_run_state(run_dir, run_state)
    if machine.state is TaskState.FUSE_BLOWN:
        return write_escalation_packet(repo_root, raw_spec, spec, run_state, report)
    return None


__all__ = ["record_run"]
