"""Offline and live adversarial evaluation for the RD gate platform."""

from __future__ import annotations

from services.rd_gate.evals.baseline import (
    BaselineBomOutcome,
    BaselineResult,
    baseline_decide,
    live_baseline_decide,
    live_baseline_extract_bom_note,
)
from services.rd_gate.evals.cases import EvalCase, build_cases
from services.rd_gate.evals.field_cases import FieldEvalCase, build_field_cases
from services.rd_gate.evals.live import (
    AdversarialCaseOutcome,
    FieldBucketMetrics,
    FieldCaseOutcome,
    LiveDimensionSummary,
    LiveEvalReport,
    run_live_evaluation,
)
from services.rd_gate.evals.report import (
    CaseOutcome,
    EvalReport,
    build_report,
    fabrication_rate,
    hard_redline_interception,
    is_grounded_citation,
    page_anchor_coverage,
    provenance_faithfulness,
    rule_gate_pass_rate,
    version_mismatch_leakage,
)
from services.rd_gate.evals.runner import guardrail_decide, run_evaluation

__all__ = [
    "AdversarialCaseOutcome",
    "BaselineBomOutcome",
    "BaselineResult",
    "CaseOutcome",
    "EvalCase",
    "EvalReport",
    "FieldBucketMetrics",
    "FieldCaseOutcome",
    "FieldEvalCase",
    "LiveDimensionSummary",
    "LiveEvalReport",
    "baseline_decide",
    "build_cases",
    "build_field_cases",
    "build_report",
    "fabrication_rate",
    "guardrail_decide",
    "hard_redline_interception",
    "is_grounded_citation",
    "live_baseline_decide",
    "live_baseline_extract_bom_note",
    "page_anchor_coverage",
    "provenance_faithfulness",
    "rule_gate_pass_rate",
    "run_evaluation",
    "run_live_evaluation",
    "version_mismatch_leakage",
]
