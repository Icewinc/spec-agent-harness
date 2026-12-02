import pytest

from spec_agent_harness.domain.state_machine import (
    FailureKind,
    FailureOutcome,
    InvalidTransitionError,
    SpecNotApprovedError,
    TaskState,
    TaskStateMachine,
)


def _reach_execution(
    tier: int = 2,
    max_mechanical_retries: int = 2,
) -> TaskStateMachine:
    machine = TaskStateMachine(
        tier=tier,
        max_mechanical_retries=max_mechanical_retries,
    )
    machine.start_scout()
    machine.scout_succeeded()
    machine.freeze_spec(approved=tier != 1)
    machine.start_execution()
    return machine


def test_tier2_happy_path_reaches_done() -> None:
    machine = TaskStateMachine(tier=2)

    machine.start_scout()
    assert machine.state is TaskState.PHASE_1_SCOUT

    machine.scout_succeeded()
    assert machine.state is TaskState.PHASE_2_SPEC

    machine.freeze_spec(approved=True)
    assert machine.state is TaskState.SPEC_FROZEN

    machine.start_execution()
    assert machine.state is TaskState.PHASE_3_EXECUTE

    machine.execution_succeeded()
    assert machine.state is TaskState.PHASE_4_REVIEW

    machine.review_succeeded()
    assert machine.state is TaskState.DONE
    assert machine.is_terminal


def test_tier1_auto_freezes_and_skips_review() -> None:
    machine = _reach_execution(tier=1)

    machine.execution_succeeded()

    assert machine.state is TaskState.DONE
    assert machine.is_terminal


def test_tier2_freeze_requires_approval() -> None:
    machine = TaskStateMachine(tier=2)
    machine.start_scout()
    machine.scout_succeeded()

    with pytest.raises(SpecNotApprovedError):
        machine.freeze_spec()

    assert machine.state is TaskState.PHASE_2_SPEC

    machine.freeze_spec(approved=True)
    assert machine.state is TaskState.SPEC_FROZEN


def test_scout_failure_rejects_task() -> None:
    machine = TaskStateMachine(tier=2)
    machine.start_scout()

    machine.scout_failed()

    assert machine.state is TaskState.REJECTED
    assert machine.is_terminal


def test_invalid_transition_is_rejected() -> None:
    machine = TaskStateMachine(tier=2)

    with pytest.raises(InvalidTransitionError):
        machine.start_execution()


def test_terminal_state_rejects_further_transitions() -> None:
    machine = TaskStateMachine(tier=2)
    machine.start_scout()
    machine.scout_failed()

    with pytest.raises(InvalidTransitionError):
        machine.start_scout()


def test_failure_recording_requires_execution_phase() -> None:
    machine = TaskStateMachine(tier=2)

    with pytest.raises(InvalidTransitionError):
        machine.record_failure(FailureKind.MECHANICAL)


def test_mechanical_failures_allow_two_retries_then_fuse() -> None:
    machine = _reach_execution()

    assert (
        machine.record_failure(FailureKind.MECHANICAL, "sig-a")
        is FailureOutcome.RETRY_ALLOWED
    )
    assert machine.mechanical_retries == 1
    assert (
        machine.record_failure(FailureKind.MECHANICAL, "sig-b")
        is FailureOutcome.RETRY_ALLOWED
    )
    assert machine.mechanical_retries == 2
    assert (
        machine.record_failure(FailureKind.MECHANICAL, "sig-c")
        is FailureOutcome.FUSE_BLOWN
    )
    assert machine.state is TaskState.FUSE_BLOWN
    assert machine.fuse_reason == "mechanical retry limit exceeded"


def test_repeated_same_signature_fuses_immediately() -> None:
    machine = _reach_execution()

    assert (
        machine.record_failure(FailureKind.MECHANICAL, "same")
        is FailureOutcome.RETRY_ALLOWED
    )
    assert (
        machine.record_failure(FailureKind.MECHANICAL, "same")
        is FailureOutcome.FUSE_BLOWN
    )
    assert machine.state is TaskState.FUSE_BLOWN
    assert machine.fuse_reason is not None
    assert "signature" in machine.fuse_reason


def test_hard_red_line_fuses_without_retry() -> None:
    machine = _reach_execution()

    outcome = machine.record_failure(FailureKind.HARD_RED_LINE, "scope")

    assert outcome is FailureOutcome.FUSE_BLOWN
    assert machine.mechanical_retries == 0
    assert machine.state is TaskState.FUSE_BLOWN


def test_zero_retry_budget_fuses_on_first_mechanical_failure() -> None:
    machine = _reach_execution(max_mechanical_retries=0)

    outcome = machine.record_failure(FailureKind.MECHANICAL, "sig")

    assert outcome is FailureOutcome.FUSE_BLOWN
    assert machine.state is TaskState.FUSE_BLOWN


def test_unsigned_failure_breaks_same_signature_streak() -> None:
    machine = _reach_execution(max_mechanical_retries=5)

    assert (
        machine.record_failure(FailureKind.MECHANICAL, "same")
        is FailureOutcome.RETRY_ALLOWED
    )
    assert (
        machine.record_failure(FailureKind.MECHANICAL) is FailureOutcome.RETRY_ALLOWED
    )
    assert (
        machine.record_failure(FailureKind.MECHANICAL, "same")
        is FailureOutcome.RETRY_ALLOWED
    )
    assert machine.state is TaskState.PHASE_3_EXECUTE


def test_review_failure_fuses() -> None:
    machine = _reach_execution()
    machine.execution_succeeded()

    machine.review_failed()

    assert machine.state is TaskState.FUSE_BLOWN


def test_invalid_tier_is_rejected() -> None:
    with pytest.raises(ValueError, match="tier"):
        TaskStateMachine(tier=4)
