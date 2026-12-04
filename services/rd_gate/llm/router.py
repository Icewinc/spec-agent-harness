"""Model router for the synthesis step.

The default mode is ``offline_deterministic``: it produces a schema-valid
result from the supplied evidence with no external call, so CI and local runs
need no API key. Every model answer — including the offline one — is validated
against a Pydantic schema; a validation failure after the configured retries
degrades the result rather than letting unvalidated text reach the gate.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable

from pydantic import BaseModel, Field, field_validator

OFFLINE_MODE = "offline_deterministic"
OPENAI_MODE = "openai_compatible"
VALID_MODES = (OFFLINE_MODE, OPENAI_MODE)


class Citation(BaseModel):
    """A page-anchored reference to a controlled document."""

    doc_id: str = Field(min_length=1)
    rev_version: str = Field(min_length=1)
    page_num: int = Field(gt=0)
    section_ref: str = Field(min_length=1)
    excerpt: str = Field(min_length=1)


class SynthesisResult(BaseModel):
    """Validated model output for the synthesis step."""

    findings: list[str] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    mode: str = Field(min_length=1)
    degraded: bool = False

    @field_validator("findings")
    @classmethod
    def _check_findings(cls, value: list[str]) -> list[str]:
        return [item for item in value if item.strip()]


class RouterSettings(BaseModel):
    """Environment-backed router configuration."""

    mode: str = OFFLINE_MODE
    base_url: str = ""
    api_key: str = ""
    model_fast: str = "offline-fast"
    model_strong: str = "offline-strong"
    timeout_seconds: int = Field(default=30, gt=0)
    max_retries: int = Field(default=1, ge=0)

    @field_validator("mode")
    @classmethod
    def _check_mode(cls, value: str) -> str:
        if value not in VALID_MODES:
            raise ValueError(f"mode must be one of {VALID_MODES}, got {value!r}")
        return value


def load_settings() -> RouterSettings:
    """Read router settings from the environment."""

    def _int(name: str, default: int) -> int:
        raw = os.environ.get(name, "").strip()
        if not raw:
            return default
        try:
            return int(raw)
        except ValueError:
            return default

    return RouterSettings(
        mode=os.environ.get("RD_GATE_LLM_MODE", "").strip() or OFFLINE_MODE,
        base_url=os.environ.get("RD_GATE_LLM_BASE_URL", "").strip(),
        api_key=os.environ.get("RD_GATE_LLM_API_KEY", "").strip(),
        model_fast=os.environ.get("RD_GATE_MODEL_FAST", "").strip() or "offline-fast",
        model_strong=os.environ.get("RD_GATE_MODEL_STRONG", "").strip()
        or "offline-strong",
        timeout_seconds=_int("RD_GATE_LLM_TIMEOUT_SECONDS", 30),
        max_retries=_int("RD_GATE_LLM_MAX_RETRIES", 1),
    )


def _offline_result(evidence: list[str]) -> SynthesisResult:
    """Build a deterministic, schema-valid result from the supplied evidence."""
    findings = [
        f"offline deterministic synthesis over {len(evidence)} evidence item(s)"
    ]
    findings.extend(f"evidence: {item}" for item in evidence)
    return SynthesisResult(
        findings=findings,
        citations=[],
        mode=OFFLINE_MODE,
        degraded=False,
    )


class ModelRouter:
    """Routes the synthesis step to the configured model mode."""

    def __init__(self, settings: RouterSettings) -> None:
        if settings.mode == OPENAI_MODE:
            if not settings.base_url:
                raise ValueError("openai_compatible mode requires RD_GATE_LLM_BASE_URL")
            if not settings.api_key:
                raise ValueError("openai_compatible mode requires RD_GATE_LLM_API_KEY")
        self._settings = settings

    def synthesize(
        self,
        *,
        question: str,
        evidence: list[str],
        rule_hits: list[str],
        raw_response_provider: Callable[[], str] | None = None,
    ) -> SynthesisResult:
        """Produce a validated synthesis result.

        ``raw_response_provider`` exists so tests can inject a raw model answer;
        when omitted the offline path answers without any external call.
        """
        if raw_response_provider is None:
            return _offline_result(evidence)

        attempts = 1 + self._settings.max_retries
        for _ in range(attempts):
            try:
                return SynthesisResult.model_validate_json(raw_response_provider())
            except (ValueError, json.JSONDecodeError):
                continue

        # An unvalidated answer must never reach the gate as a conclusion, so
        # the router degrades instead of forwarding it.
        return SynthesisResult(
            findings=["model output failed schema validation"],
            citations=[],
            mode=self._settings.mode,
            degraded=True,
        )
