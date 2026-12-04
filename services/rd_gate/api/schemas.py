"""Request and response contracts for the RD gate API.

``input_payload`` and ``result_payload`` are the two JSONB columns every
consumer depends on, so they are pinned here as validated models rather than
left as free-form dictionaries.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, model_validator

JobType = Literal["esp32_panic", "smps_dvt_release"]
HumanDecision = Literal["APPROVED", "REJECTED", "PATCHED"]
GateDecisionValue = Literal["PENDING", "PASS", "NEEDS_REVIEW", "FALLBACK"]
ScenarioType = Literal[
    "errata_hit",
    "version_mismatch",
    "dvt_redline",
    "incomplete_panic",
    "hallucination_trap",
]

_ESP32_REQUIRED = ("raw_log", "chip_rev", "idf_version")
_DVT_REQUIRED = ("measurements", "spec_rev")


class CreateJobRequest(BaseModel):
    """Payload for ``POST /api/v1/jobs``."""

    idempotency_key: str = Field(min_length=1)
    job_type: JobType
    target_component: str = Field(min_length=1)
    rev_version: str = Field(min_length=1)
    input_payload: dict[str, Any]

    @model_validator(mode="after")
    def _check_input_payload(self) -> CreateJobRequest:
        if not self.idempotency_key.strip():
            raise ValueError("idempotency_key must not be blank")

        missing = [
            field
            for field in (
                _ESP32_REQUIRED if self.job_type == "esp32_panic" else _DVT_REQUIRED
            )
            if field not in self.input_payload
        ]
        if missing:
            raise ValueError(
                f"{self.job_type} input_payload is missing: {', '.join(missing)}"
            )
        return self


class ReviewRequest(BaseModel):
    """Payload for ``POST /api/v1/jobs/{job_id}/review``."""

    reviewer: str = Field(min_length=1)
    decision: HumanDecision
    correction_notes: str = ""
    promote_to_golden: bool = False
    scenario_type: ScenarioType | None = None

    @model_validator(mode="after")
    def _check_golden_scenario(self) -> ReviewRequest:
        if self.promote_to_golden and self.scenario_type is None:
            raise ValueError("scenario_type is required when promote_to_golden is set")
        return self


class JobEventModel(BaseModel):
    """A single immutable state-machine event."""

    event_id: int
    step_name: str
    event_type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class JobDetail(BaseModel):
    """Response for ``GET /api/v1/jobs/{job_id}``."""

    job_id: str
    job_type: str
    target_component: str
    rev_version: str
    current_state: str
    gate_decision: str
    final_human_decision: str | None = None
    result_payload: dict[str, Any] | None = None
    events: list[JobEventModel] = Field(default_factory=list)


class CreateJobResponse(BaseModel):
    """Response for ``POST /api/v1/jobs``."""

    job_id: str
    current_state: str
    gate_decision: str


class ReviewResponse(BaseModel):
    """Response for ``POST /api/v1/jobs/{job_id}/review``."""

    review_id: str
    job_id: str
    final_human_decision: str
    golden_case_id: str | None = None


class HealthResponse(BaseModel):
    """Response for ``GET /healthz``."""

    status: str
    database: str


NonBlankStr = Annotated[str, Field(min_length=1)]
