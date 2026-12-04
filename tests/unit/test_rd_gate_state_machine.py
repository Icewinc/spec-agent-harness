"""Explicit job state machine checks for the RD gate platform.

``current_state`` tracks lifecycle progress while ``gate_decision`` records the
machine verdict; the two are deliberately decoupled, so a human review can be
recorded without rewriting the original machine decision.
"""

from __future__ import annotations

import pytest

from services.rd_gate.workflows.state_machine import (
    JobState,
    StateTransitionError,
    can_transition,
    next_state,
    transition,
)


def test_happy_path_reaches_completed() -> None:
    state = JobState.INIT
    for target in (
        JobState.PARSE_INPUT,
        JobState.FAST_RULE_CHECK,
        JobState.DOC_RETRIEVE,
        JobState.SYNTHESIZE,
        JobState.GATE_DECIDE,
        JobState.COMPLETED,
    ):
        state = transition(state, target)

    assert state is JobState.COMPLETED


def test_fast_path_skips_retrieval_and_synthesis() -> None:
    state = transition(JobState.INIT, JobState.PARSE_INPUT)
    state = transition(state, JobState.FAST_RULE_CHECK)
    state = transition(state, JobState.GATE_DECIDE)

    assert state is JobState.GATE_DECIDE
    assert can_transition(JobState.FAST_RULE_CHECK, JobState.GATE_DECIDE)


def test_illegal_transition_is_rejected() -> None:
    with pytest.raises(StateTransitionError):
        transition(JobState.INIT, JobState.COMPLETED)


def test_skipping_parse_input_is_rejected() -> None:
    with pytest.raises(StateTransitionError):
        transition(JobState.INIT, JobState.DOC_RETRIEVE)


def test_terminal_state_accepts_no_further_transition() -> None:
    with pytest.raises(StateTransitionError):
        transition(JobState.COMPLETED, JobState.GATE_DECIDE)


def test_failed_state_is_terminal() -> None:
    with pytest.raises(StateTransitionError):
        transition(JobState.FAILED, JobState.INIT)


def test_any_active_state_can_fail() -> None:
    for state in (
        JobState.INIT,
        JobState.PARSE_INPUT,
        JobState.FAST_RULE_CHECK,
        JobState.DOC_RETRIEVE,
        JobState.SYNTHESIZE,
        JobState.GATE_DECIDE,
    ):
        assert can_transition(state, JobState.FAILED)


def test_next_state_follows_the_linear_path() -> None:
    assert next_state(JobState.INIT) is JobState.PARSE_INPUT
    assert next_state(JobState.PARSE_INPUT) is JobState.FAST_RULE_CHECK
    assert next_state(JobState.DOC_RETRIEVE) is JobState.SYNTHESIZE


def test_next_state_from_fast_rule_check_prefers_retrieval() -> None:
    """Without a fast-path hit the job continues into retrieval."""
    assert next_state(JobState.FAST_RULE_CHECK) is JobState.DOC_RETRIEVE


def test_next_state_of_terminal_state_is_none() -> None:
    assert next_state(JobState.COMPLETED) is None
    assert next_state(JobState.FAILED) is None


def test_can_transition_reports_false_without_raising() -> None:
    assert can_transition(JobState.INIT, JobState.COMPLETED) is False
    assert can_transition(JobState.INIT, JobState.PARSE_INPUT) is True


def test_transition_is_pure_and_repeatable() -> None:
    first = transition(JobState.INIT, JobState.PARSE_INPUT)
    second = transition(JobState.INIT, JobState.PARSE_INPUT)

    assert first is second


def test_state_values_match_the_database_check_constraint() -> None:
    """The enum must stay aligned with schema.sql's current_state CHECK."""
    expected = {
        "INIT",
        "PARSE_INPUT",
        "FAST_RULE_CHECK",
        "DOC_RETRIEVE",
        "SYNTHESIZE",
        "GATE_DECIDE",
        "COMPLETED",
        "FAILED",
    }

    assert {state.value for state in JobState} == expected


def test_terminal_states_are_completed_and_failed() -> None:
    from services.rd_gate.workflows.state_machine import TERMINAL_STATES

    assert TERMINAL_STATES == frozenset({JobState.COMPLETED, JobState.FAILED})
