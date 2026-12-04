"""Offline adversarial evaluation for the RD gate platform."""

from __future__ import annotations

from services.rd_gate.evals.baseline import BaselineResult, baseline_decide
from services.rd_gate.evals.cases import EvalCase, build_cases
from services.rd_gate.evals.report import (
    CaseOutcome,
    EvalReport,
    build_report,
    fabrication_rate,
    hard_redline_interception,
    page_anchor_coverage,
    version_mismatch_leakage,
)
from services.rd_gate.evals.runner import guardrail_decide, run_evaluation

__all__ = [
    "BaselineResult",
    "CaseOutcome",
    "EvalCase",
    "EvalReport",
    "baseline_decide",
    "build_cases",
    "build_report",
    "fabrication_rate",
    "guardrail_decide",
    "hard_redline_interception",
    "page_anchor_coverage",
    "run_evaluation",
    "version_mismatch_leakage",
]
