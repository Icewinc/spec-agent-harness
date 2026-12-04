"""Explicit job lifecycle state machine.

``current_state`` tracks lifecycle progress; ``gate_decision`` is a separate
column that records the machine verdict. Keeping them decoupled lets a human
review be recorded without rewriting the original machine decision.

The allowed transitions mirror ``diagnose_jobs.current_state``'s CHECK
constraint in ``schema.sql``; :func:`JobState` values must stay aligned with it.
"""

from __future__ import annotations

from enum import StrEnum


class JobState(StrEnum):
    """Lifecycle states of a diagnosis job."""

    INIT = "INIT"
    PARSE_INPUT = "PARSE_INPUT"
    FAST_RULE_CHECK = "FAST_RULE_CHECK"
    DOC_RETRIEVE = "DOC_RETRIEVE"
    SYNTHESIZE = "SYNTHESIZE"
    GATE_DECIDE = "GATE_DECIDE"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class StateTransitionError(ValueError):
    """Raised when a requested transition is not allowed."""


TERMINAL_STATES = frozenset({JobState.COMPLETED, JobState.FAILED})

# FAST_RULE_CHECK has two successors: a hit on a known hard red line jumps
# straight to GATE_DECIDE, otherwise the job continues into retrieval.
_TRANSITIONS: dict[JobState, frozenset[JobState]] = {
    JobState.INIT: frozenset({JobState.PARSE_INPUT, JobState.FAILED}),
    JobState.PARSE_INPUT: frozenset({JobState.FAST_RULE_CHECK, JobState.FAILED}),
    JobState.FAST_RULE_CHECK: frozenset(
        {JobState.DOC_RETRIEVE, JobState.GATE_DECIDE, JobState.FAILED}
    ),
    JobState.DOC_RETRIEVE: frozenset({JobState.SYNTHESIZE, JobState.FAILED}),
    JobState.SYNTHESIZE: frozenset({JobState.GATE_DECIDE, JobState.FAILED}),
    JobState.GATE_DECIDE: frozenset({JobState.COMPLETED, JobState.FAILED}),
    JobState.COMPLETED: frozenset(),
    JobState.FAILED: frozenset(),
}

# The linear path, used when no fast path applies.
_NEXT: dict[JobState, JobState] = {
    JobState.INIT: JobState.PARSE_INPUT,
    JobState.PARSE_INPUT: JobState.FAST_RULE_CHECK,
    JobState.FAST_RULE_CHECK: JobState.DOC_RETRIEVE,
    JobState.DOC_RETRIEVE: JobState.SYNTHESIZE,
    JobState.SYNTHESIZE: JobState.GATE_DECIDE,
    JobState.GATE_DECIDE: JobState.COMPLETED,
}


def can_transition(current: JobState, target: JobState) -> bool:
    """Report whether ``current → target`` is allowed."""
    return target in _TRANSITIONS[current]


def transition(current: JobState, target: JobState) -> JobState:
    """Return ``target`` when the transition is allowed, else raise.

    An illegal transition is an error rather than a silent no-op: a job that
    skips a step would otherwise look healthy while never having been checked.
    """
    if not can_transition(current, target):
        raise StateTransitionError(f"illegal transition: {current} -> {target}")
    return target


def next_state(current: JobState) -> JobState | None:
    """Return the next state on the linear path, or ``None`` when terminal."""
    return _NEXT.get(current)
