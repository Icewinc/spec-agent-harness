"""Pure task state machine with two-tier circuit-breaker rules."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class TaskState(StrEnum):
    """Lifecycle states of one atomic task."""

    IDLE = "IDLE"
    PHASE_1_SCOUT = "PHASE_1_SCOUT"
    PHASE_2_SPEC = "PHASE_2_SPEC"
    SPEC_FROZEN = "SPEC_FROZEN"
    PHASE_3_EXECUTE = "PHASE_3_EXECUTE"
    PHASE_4_REVIEW = "PHASE_4_REVIEW"
    DONE = "DONE"
    REJECTED = "REJECTED"
    FUSE_BLOWN = "FUSE_BLOWN"


class FailureKind(StrEnum):
    """How severe a failed gate attempt is."""

    MECHANICAL = "MECHANICAL"
    HARD_RED_LINE = "HARD_RED_LINE"


class FailureOutcome(StrEnum):
    """Decision returned after recording a failure."""

    RETRY_ALLOWED = "RETRY_ALLOWED"
    FUSE_BLOWN = "FUSE_BLOWN"


class InvalidTransitionError(ValueError):
    """Raised when a transition is not valid from the current state."""


class SpecNotApprovedError(ValueError):
    """Raised when Tier 2/3 spec freezing lacks explicit approval."""


_TERMINAL_STATES = frozenset({TaskState.DONE, TaskState.REJECTED, TaskState.FUSE_BLOWN})


@dataclass
class TaskStateMachine:
    """Tracks one task through the four-phase workflow."""

    tier: int
    max_mechanical_retries: int = 2
    state: TaskState = TaskState.IDLE
    mechanical_retries: int = 0
    last_error_signature: str | None = None
    consecutive_same_signature: int = 0
    fuse_reason: str | None = None

    def __post_init__(self) -> None:
        if self.tier not in (1, 2, 3):
            raise ValueError("tier must be 1, 2, or 3")
        if self.max_mechanical_retries < 0:
            raise ValueError("max_mechanical_retries must be non-negative")

    @property
    def is_terminal(self) -> bool:
        return self.state in _TERMINAL_STATES

    def start_scout(self) -> None:
        self._require_state(TaskState.IDLE)
        self.state = TaskState.PHASE_1_SCOUT

    def scout_succeeded(self) -> None:
        self._require_state(TaskState.PHASE_1_SCOUT)
        self.state = TaskState.PHASE_2_SPEC

    def scout_failed(self) -> None:
        self._require_state(TaskState.PHASE_1_SCOUT)
        self.state = TaskState.REJECTED

    def freeze_spec(self, *, approved: bool = False) -> None:
        """Freeze the spec; Tier 1 auto-freezes without human sign-off."""
        self._require_state(TaskState.PHASE_2_SPEC)
        if self.tier != 1 and not approved:
            raise SpecNotApprovedError(
                "Tier 2/3 specs require explicit approval before freezing"
            )
        self.state = TaskState.SPEC_FROZEN

    def start_execution(self) -> None:
        self._require_state(TaskState.SPEC_FROZEN)
        self.state = TaskState.PHASE_3_EXECUTE

    def record_failure(
        self,
        kind: FailureKind,
        error_signature: str | None = None,
    ) -> FailureOutcome:
        """Apply the two-tier circuit breaker and return the retry decision."""
        self._require_state(TaskState.PHASE_3_EXECUTE)
        if kind is FailureKind.HARD_RED_LINE:
            return self._fuse("hard red line violation")

        if error_signature is None:
            self.last_error_signature = None
            self.consecutive_same_signature = 0
        else:
            if error_signature == self.last_error_signature:
                self.consecutive_same_signature += 1
            else:
                self.last_error_signature = error_signature
                self.consecutive_same_signature = 1
            if self.consecutive_same_signature >= 2:
                return self._fuse("repeated identical error signature")

        self.mechanical_retries += 1
        if self.mechanical_retries > self.max_mechanical_retries:
            return self._fuse("mechanical retry limit exceeded")
        return FailureOutcome.RETRY_ALLOWED

    def execution_succeeded(self) -> None:
        self._require_state(TaskState.PHASE_3_EXECUTE)
        self.state = TaskState.DONE if self.tier == 1 else TaskState.PHASE_4_REVIEW

    def review_succeeded(self) -> None:
        self._require_state(TaskState.PHASE_4_REVIEW)
        self.state = TaskState.DONE

    def review_failed(self) -> None:
        self._require_state(TaskState.PHASE_4_REVIEW)
        self._fuse("review found hidden breakage or architecture violation")

    def _require_state(self, expected: TaskState) -> None:
        if self.state is not expected:
            raise InvalidTransitionError(
                f"invalid transition from {self.state} (expected {expected})"
            )

    def _fuse(self, reason: str) -> FailureOutcome:
        self.state = TaskState.FUSE_BLOWN
        self.fuse_reason = reason
        return FailureOutcome.FUSE_BLOWN


__all__ = [
    "FailureKind",
    "FailureOutcome",
    "InvalidTransitionError",
    "SpecNotApprovedError",
    "TaskState",
    "TaskStateMachine",
]
