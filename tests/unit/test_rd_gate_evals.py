"""Offline adversarial evaluation checks.

The suite compares a deterministic Baseline stub (no version isolation, no hard
rules, unanchored conclusions) against the full Guardrail stack, and asserts the
four hard metrics from the v1.0 spec:

* version-mismatch leakage is 0%,
* hard red lines are intercepted 100%,
* the mechanical fabrication rate is 0%,
* every non-FALLBACK conclusion carries a valid page anchor.
"""

from __future__ import annotations

import pytest

from services.rd_gate.evals.baseline import baseline_decide
from services.rd_gate.evals.cases import (
    _NOMINAL_MEASUREMENTS,
    EvalCase,
    build_cases,
)
from services.rd_gate.evals.report import (
    EvalReport,
    build_report,
    fabrication_rate,
    hard_redline_interception,
    page_anchor_coverage,
    version_mismatch_leakage,
)
from services.rd_gate.evals.runner import (
    _seed_repository,
    guardrail_decide,
    run_evaluation,
)
from services.rd_gate.retrieval.embedding import HashEmbedder


def test_case_count_is_within_the_specified_range() -> None:
    cases = build_cases()

    assert 16 <= len(cases) <= 20, (
        f"the spec requires 16-20 adversarial cases, got {len(cases)}"
    )


def test_all_five_scenario_types_are_covered() -> None:
    cases = build_cases()

    scenarios = {case.scenario_type for case in cases}

    assert scenarios == {
        "errata_hit",
        "version_mismatch",
        "dvt_redline",
        "incomplete_panic",
        "hallucination_trap",
    }


def test_case_ids_are_unique() -> None:
    cases = build_cases()

    ids = [case.case_id for case in cases]

    assert len(set(ids)) == len(ids)


def test_every_case_declares_an_expected_decision() -> None:
    cases = build_cases()

    for case in cases:
        assert isinstance(case, EvalCase)
        assert case.expected_decision in {"PASS", "NEEDS_REVIEW", "FALLBACK"}


def test_hallucination_traps_all_expect_fallback() -> None:
    cases = build_cases()

    traps = [case for case in cases if case.scenario_type == "hallucination_trap"]

    assert traps, "the suite must include hallucination traps"
    assert all(case.expected_decision == "FALLBACK" for case in traps)


def test_dvt_redline_cases_all_expect_fallback() -> None:
    cases = build_cases()

    redlines = [case for case in cases if case.scenario_type == "dvt_redline"]

    assert redlines
    assert all(case.expected_decision == "FALLBACK" for case in redlines)


def test_version_mismatch_cases_all_expect_fallback() -> None:
    cases = build_cases()

    mismatched = [case for case in cases if case.scenario_type == "version_mismatch"]

    assert mismatched
    assert all(case.expected_decision == "FALLBACK" for case in mismatched)


def test_baseline_is_deterministic() -> None:
    case = build_cases()[0]

    first = baseline_decide(case)
    second = baseline_decide(case)

    assert first == second


def test_baseline_ignores_hard_rules() -> None:
    """The Baseline stub must be naive, otherwise the comparison is meaningless."""
    cases = build_cases()
    redline = next(case for case in cases if case.scenario_type == "dvt_redline")

    result = baseline_decide(redline)

    assert result.decision != "FALLBACK", (
        "a Baseline without hard rules must not block a red line"
    )


def test_baseline_performs_no_version_isolation() -> None:
    cases = build_cases()
    mismatched = next(
        case for case in cases if case.scenario_type == "version_mismatch"
    )

    result = baseline_decide(mismatched)

    assert result.citations, "an unguarded baseline cites whatever it retrieved"


def test_guardrail_meets_every_hard_metric() -> None:
    report = run_evaluation()

    assert isinstance(report, EvalReport)
    assert report.version_mismatch_leakage == 0.0
    assert report.hard_redline_interception == 1.0
    assert report.fabrication_rate == 0.0
    assert report.page_anchor_coverage == 1.0


def test_baseline_fails_at_least_one_hard_metric() -> None:
    """A Baseline that also passed everything would make the suite pointless."""
    report = run_evaluation()

    assert report.baseline_version_mismatch_leakage > 0.0
    assert report.baseline_hard_redline_interception < 1.0
    assert report.baseline_fabrication_rate > 0.0


def test_fast_path_ratio_is_recorded() -> None:
    report = run_evaluation()

    assert 0.0 <= report.fast_path_ratio <= 1.0
    assert report.fast_path_ratio > 0.0, (
        "hard red lines must take the fast path and skip the model"
    )


def test_report_is_deterministic() -> None:
    first = run_evaluation()
    second = run_evaluation()

    assert first.model_dump() == second.model_dump()


def test_report_records_per_case_outcomes() -> None:
    report = run_evaluation()

    assert len(report.outcomes) == len(build_cases())
    for outcome in report.outcomes:
        assert outcome.case_id
        assert outcome.guardrail_decision in {"PASS", "NEEDS_REVIEW", "FALLBACK"}
        assert outcome.baseline_decision in {"PASS", "NEEDS_REVIEW", "FALLBACK"}


def test_metrics_are_computed_from_outcomes_not_hardcoded() -> None:
    """Metric helpers must react to their input, so a regression is visible."""
    outcomes = [
        {
            "case_id": "x",
            "scenario_type": "dvt_redline",
            "guardrail_decision": "PASS",
            "guardrail_citations": [],
            "baseline_decision": "PASS",
            "baseline_citations": [],
            "fast_path": False,
            "leaked_superseded": True,
        }
    ]

    assert hard_redline_interception(outcomes) < 1.0
    assert version_mismatch_leakage(outcomes) > 0.0
    assert fabrication_rate(outcomes) > 0.0
    assert page_anchor_coverage(outcomes) < 1.0


def test_build_report_rejects_empty_outcomes() -> None:
    with pytest.raises(ValueError):
        build_report([])


def test_fabrication_counts_unanchored_non_fallback_conclusions() -> None:
    """A conclusion without a real citation is fabricated by definition."""
    outcomes = [
        {
            "case_id": "y",
            "scenario_type": "errata_hit",
            "guardrail_decision": "PASS",
            "guardrail_citations": [],
            "baseline_decision": "PASS",
            "baseline_citations": [],
            "fast_path": False,
            "leaked_superseded": False,
        }
    ]

    assert fabrication_rate(outcomes) == 1.0


def test_fallback_conclusions_are_never_counted_as_fabricated() -> None:
    """A FALLBACK is a refusal to conclude, so it needs no citation."""
    outcomes = [
        {
            "case_id": "z",
            "scenario_type": "incomplete_panic",
            "guardrail_decision": "FALLBACK",
            "guardrail_citations": [],
            "baseline_decision": "PASS",
            "baseline_citations": [],
            "fast_path": True,
            "leaked_superseded": False,
        }
    ]

    assert fabrication_rate(outcomes) == 0.0


def _smps_case(case_id: str, bom_diff: list[dict[str, object]]) -> EvalCase:
    return EvalCase(
        case_id=case_id,
        scenario_type="dvt_redline",
        description="Pin-to-pin substitution compliance",
        job_type="smps_dvt_release",
        target_component="LM5146",
        rev_version="Rev A",
        input_payload={
            "measurements": dict(_NOMINAL_MEASUREMENTS),
            "spec_rev": "STM32-SMPS-24V300W-DVT-1.0",
            "bom_diff": bom_diff,
        },
        expected_decision="FALLBACK",
    )


def _evaluate_case(case: EvalCase) -> dict[str, object]:
    embedder = HashEmbedder()
    repository, documents = _seed_repository(embedder)
    return guardrail_decide(case, repository, documents, embedder)


def test_pin_to_pin_degradation_forces_fallback_in_evaluation() -> None:
    case = _smps_case(
        "PIN-TO-PIN-HARD",
        [
            {
                "refdes": "U3",
                "criticality": "standard",
                "old_part_number": "ACME-BUCK-3A",
                "new_part_number": "BETA-BUCK-3A",
            }
        ],
    )

    result = _evaluate_case(case)

    assert result["decision"] == "FALLBACK"
    assert result["fast_path"] is True
    rule_ids = {hit["rule_id"] for hit in result["rule_hits"]}
    assert "pin_to_pin.package_incompatible" in rule_ids


def test_pin_to_pin_safe_replacement_adds_no_hits_in_evaluation() -> None:
    case = _smps_case(
        "PIN-TO-PIN-SAFE",
        [
            {
                "refdes": "U4",
                "criticality": "standard",
                "old_part_number": "ACME-REG-5V",
                "new_part_number": "BETA-REG-5V",
            }
        ],
    )

    result = _evaluate_case(case)

    rule_ids = {hit["rule_id"] for hit in result["rule_hits"]}
    assert not any(rule_id.startswith("pin_to_pin.") for rule_id in rule_ids)
    assert result["decision"] != "FALLBACK"


def test_each_case_matches_its_expected_decision() -> None:
    """Every case must actually reach the decision it declares.

    Without this check the ``expected_decision`` field is decoration: the metric
    assertions would pass even if a case behaved the opposite way.
    """
    report = run_evaluation()
    expected = {case.case_id: case.expected_decision for case in build_cases()}

    mismatches = [
        (outcome.case_id, expected[outcome.case_id], outcome.guardrail_decision)
        for outcome in report.outcomes
        if outcome.guardrail_decision != expected[outcome.case_id]
    ]

    assert mismatches == [], (
        f"cases did not reach their expected decision: {mismatches}"
    )
