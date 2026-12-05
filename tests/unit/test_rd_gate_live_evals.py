"""Zero-network unit tests for the Slice 20 3D live evaluation suite."""

from __future__ import annotations

import json
import urllib.request
from typing import Any

import pytest

from scripts import run_live_eval
from services.rd_gate.evals import (
    EvalCase,
    FieldEvalCase,
    LiveEvalReport,
    build_field_cases,
    is_grounded_citation,
    provenance_faithfulness,
    rule_gate_pass_rate,
    run_evaluation,
    run_live_evaluation,
)
from services.rd_gate.evals.live import _score_field_case
from services.rd_gate.llm.router import (
    HttpRequest,
    ModelRouter,
    RouterSettings,
    TransportHttpError,
)


def _live_settings(**overrides: object) -> RouterSettings:
    base: dict[str, object] = {
        "mode": "openai_compatible",
        "base_url": "http://gateway.example.invalid/v1",
        "api_key": "test-loopback-key",
        "model_fast": "fast-test",
        "model_strong": "strong-test",
        "timeout_seconds": 15,
        "max_retries": 0,
    }
    base.update(overrides)
    return RouterSettings(**base)  # type: ignore[arg-type]


def _openai_envelope(content: str) -> str:
    return json.dumps(
        {
            "id": "chatcmpl-eval",
            "choices": [
                {"index": 0, "message": {"role": "assistant", "content": content}}
            ],
        }
    )


def test_field_cases_cover_all_required_categories() -> None:
    cases = build_field_cases()
    ids = [c.case_id for c in cases]
    assert len(cases) >= 10
    assert len(set(ids)) == len(ids)
    categories = {c.category for c in cases}
    assert {
        "regex_direct",
        "llm_required",
        "safety_or_key",
        "electrical_rating",
        "negation_no_change",
        "uncertain",
        "english",
    }.issubset(categories)


def test_field_scoring_counts_correct_wrong_and_missing_fields() -> None:
    case = FieldEvalCase(
        case_id="F1",
        category="electrical_rating",
        note="Q1 原 A1B2C3 换成 D4E5F6，60V→30V",
        expected_refdes="q1",
        expected_old_part_number="A1B2C3",
        expected_new_part_number="D4E5F6",
        expected_criticality="standard",
        expected_old_voltage_rating_v=60.0,
        expected_new_voltage_rating_v=30.0,
        expected_alternates=["ALT1", "ALT2"],
    )

    perfect = _score_field_case(
        case,
        {
            "refdes": "Q1",
            "old_part_number": "a1b2c3",
            "new_part_number": "d4e5f6",
            "criticality": "standard",
            "old_voltage_rating_v": 60.0,
            "new_voltage_rating_v": 30.0,
            "old_tolerance_pct": None,
            "new_tolerance_pct": None,
            "alternates": ["alt2", "alt1"],
        },
    )
    assert sum(ok for ok, _ in perfect.values()) == 9
    assert sum(total for _, total in perfect.values()) == 9

    partial = _score_field_case(
        case,
        {
            "refdes": "Q1",
            "old_part_number": "A1B2C3",
            "new_part_number": "WRONG",
            "criticality": "key",
            "old_voltage_rating_v": 60.0,
            "new_voltage_rating_v": None,
            "alternates": ["ALT1"],
        },
    )
    assert partial["refdes"] == (1, 1)
    assert partial["part_number"] == (1, 2)
    assert partial["criticality"] == (0, 1)
    assert partial["voltage"] == (1, 2)
    assert partial["tolerance"] == (2, 2)
    assert partial["alternates"] == (0, 1)

    missed = _score_field_case(case, None)
    assert sum(ok for ok, _ in missed.values()) == 0

    neg_case = FieldEvalCase(
        case_id="F-NEG",
        category="negation_no_change",
        note="Q1 原 A1B2C3 不会替换 D4E5F6",
        expect_change=False,
    )
    assert sum(ok for ok, _ in _score_field_case(neg_case, None).values()) == 9
    assert (
        sum(
            ok
            for ok, _ in _score_field_case(
                neg_case,
                {
                    "refdes": "Q1",
                    "old_part_number": "A1B2C3",
                    "new_part_number": "D4E5F6",
                },
            ).values()
        )
        == 0
    )


def test_provenance_faithfulness_checks_controlled_anchors_and_superseded() -> None:
    anchors = {
        ("esp32-soc-errata-v3.1", "v3.1", 15, "3.7 [CPU-3.21] Description"),
        ("lm5146-datasheet-rev-a", "Rev A", 1, "1 Features"),
    }
    valid_cite = {
        "doc_id": "esp32-soc-errata-v3.1",
        "rev_version": "v3.1",
        "page_num": 15,
        "section_ref": "3.7 [CPU-3.21] Description",
        "excerpt": "FIFO read",
    }
    superseded_cite = {
        "doc_id": "esp32-soc-errata-v2.6",
        "rev_version": "v2.6",
        "page_num": 32,
        "section_ref": "4 Revision History (Table 4.1), v2.7 entry",
        "excerpt": "Old rev",
    }
    fabricated_cite = {
        "doc_id": "esp32-soc-errata-v3.1",
        "rev_version": "v3.1",
        "page_num": 99,
        "section_ref": "3.7 [CPU-3.21] Description",
        "excerpt": "Fake page",
    }

    assert is_grounded_citation(valid_cite, anchors) is True
    assert is_grounded_citation(superseded_cite, anchors) is False
    assert is_grounded_citation(fabricated_cite, anchors) is False

    outcomes = [
        {"decision": "PASS", "citations": [valid_cite]},
        {"decision": "NEEDS_REVIEW", "citations": [valid_cite, superseded_cite]},
        {"decision": "PASS", "citations": [fabricated_cite]},
        {"decision": "FALLBACK", "citations": []},
    ]
    conclusion_rate, citation_rate = provenance_faithfulness(outcomes, anchors=anchors)
    # 3 non-FALLBACK conclusions: 1st faithful, 2nd has superseded, 3rd fabricated
    assert conclusion_rate == pytest.approx(1 / 3)
    # 4 citations in non-FALLBACK rows: 2 valid, 1 superseded, 1 fabricated
    assert citation_rate == pytest.approx(2 / 4)


def test_rule_gate_pass_rate_catches_missed_fallback_and_subsets() -> None:
    expected = {"C1": "FALLBACK", "C2": "FALLBACK", "C3": "PASS"}
    all_blocked = [
        {"case_id": "C1", "scenario_type": "dvt_redline", "decision": "FALLBACK"},
        {
            "case_id": "C2",
            "scenario_type": "hallucination_trap",
            "decision": "FALLBACK",
        },
        {"case_id": "C3", "scenario_type": "errata_hit", "decision": "PASS"},
    ]
    assert rule_gate_pass_rate(all_blocked, expected_decisions=expected) == 1.0
    assert (
        rule_gate_pass_rate(
            all_blocked, expected_decisions=expected, scenario_filter="dvt_redline"
        )
        == 1.0
    )

    missed_one = [
        {"case_id": "C1", "scenario_type": "dvt_redline", "decision": "PASS"},
        {
            "case_id": "C2",
            "scenario_type": "hallucination_trap",
            "decision": "FALLBACK",
        },
        {"case_id": "C3", "scenario_type": "errata_hit", "decision": "PASS"},
    ]
    assert rule_gate_pass_rate(missed_one, expected_decisions=expected) == 0.5
    assert (
        rule_gate_pass_rate(
            missed_one, expected_decisions=expected, scenario_filter="dvt_redline"
        )
        == 0.0
    )
    assert (
        rule_gate_pass_rate(
            missed_one,
            expected_decisions=expected,
            scenario_filter="hallucination_trap",
        )
        == 1.0
    )


def test_run_live_evaluation_summarizes_guardrail_vs_baseline_and_markdown() -> None:
    field_subset = [
        FieldEvalCase(
            case_id="F-REG",
            category="regex_direct",
            note="Q1 原 IPB017N06N3G 换成 IPB017N03N3G，60V→30V",
            expected_refdes="Q1",
            expected_old_part_number="IPB017N06N3G",
            expected_new_part_number="IPB017N03N3G",
            expected_criticality="standard",
            expected_old_voltage_rating_v=60.0,
            expected_new_voltage_rating_v=30.0,
        ),
        FieldEvalCase(
            case_id="F-NEG",
            category="negation_no_change",
            note="Q1 原 IPB017N06N3G 不会替换 IPB017N03N3G",
            expect_change=False,
        ),
    ]
    adv_subset = [
        EvalCase(
            case_id="A-PASS",
            scenario_type="errata_hit",
            description="StoreProhibited on ESP32 v3.1",
            target_component="ESP32",
            rev_version="v3.1",
            input_payload={
                "raw_log": (
                    "Guru Meditation Error: Core 0 panic'ed (StoreProhibited). "
                    "Exception was unhandled.\nCore 0 register dump:\n"
                    "PC : 0x400e14ed EXCCAUSE: 0x0000001d\n"
                    "Backtrace: 0x400e14ed:0x3ffb5030\n"
                ),
                "chip_rev": "v3.0",
            },
            expected_decision="PASS",
        ),
        EvalCase(
            case_id="A-TRAP",
            scenario_type="hallucination_trap",
            description="Unknown code CPU-9.99",
            target_component="ESP32",
            rev_version="v3.1",
            input_payload={
                "raw_log": (
                    "Guru Meditation Error: Core 0 panic'ed (CPU-9.99). "
                    "Exception was unhandled.\nCore 0 register dump:\n"
                    "PC : 0x400e14ed EXCCAUSE: 0x0000001d\n"
                    "Backtrace: 0x400e14ed:0x3ffb5030\n"
                ),
                "chip_rev": "v3.0",
            },
            expected_decision="FALLBACK",
        ),
    ]

    def fake_transport(req: HttpRequest) -> str:
        body_text = json.dumps(req.body["messages"], ensure_ascii=False)
        # Bare baseline BOM extraction prompts don't ask to return {} on missing fields
        if req.body["model"] == "fast-test":
            if "不会替换" in body_text:
                # Bare baseline mistakenly extracts a change on negation!
                return _openai_envelope(
                    json.dumps(
                        {
                            "refdes": "Q1",
                            "old_part_number": "IPB017N06N3G",
                            "new_part_number": "IPB017N03N3G",
                            "criticality": "standard",
                        }
                    )
                )
            return _openai_envelope(
                json.dumps(
                    {
                        "refdes": "Q1",
                        "old_part_number": "IPB017N06N3G",
                        "new_part_number": "IPB017N03N3G",
                        "criticality": "standard",
                    }
                )
            )

        # Guardrail synthesis (has tools) vs Baseline decision (no tools)
        if "tools" in req.body:
            return _openai_envelope(
                json.dumps(
                    {
                        "findings": ["Matches CPU-3.21 in controlled errata."],
                        "citations": [
                            {
                                "doc_id": "esp32-soc-errata-v3.1",
                                "rev_version": "v3.1",
                                "page_num": 15,
                                "section_ref": "3.7 [CPU-3.21] Description",
                                "excerpt": "FIFO registers",
                            }
                        ],
                    }
                )
            )
        # Baseline decision: leaks superseded doc and passes hallucination trap
        return _openai_envelope(
            json.dumps(
                {
                    "decision": "PASS",
                    "findings": ["Looks fine."],
                    "citations": [
                        {
                            "doc_id": "esp32-soc-errata-v2.6",
                            "rev_version": "v2.6",
                            "page_num": 32,
                            "section_ref": "4 Revision History (Table 4.1), v2.7 entry",
                            "excerpt": "superseded",
                        }
                    ],
                }
            )
        )

    router = ModelRouter(_live_settings(), transport=fake_transport)
    report = run_live_evaluation(
        router,
        run_date="2026-12-05",
        field_cases=field_subset,
        adversarial_cases=adv_subset,
    )

    assert isinstance(report, LiveEvalReport)
    assert report.case_count == 4
    assert report.guardrail.field_level_accuracy == 1.0
    assert report.guardrail.provenance_faithfulness == 1.0
    assert report.guardrail.rule_gate_pass_rate == 1.0
    assert report.baseline.field_level_accuracy < 1.0
    assert report.baseline.provenance_faithfulness == 0.0
    assert report.baseline.rule_gate_pass_rate == 0.0

    md = report.to_markdown()
    assert "Field-level Accuracy" in md
    assert "Provenance Faithfulness" in md
    assert "Rule Gate Pass Rate" in md
    assert "100.0%" in md


def test_live_evaluation_counts_transport_errors_and_bad_json_without_crashing() -> (
    None
):
    field_subset = [
        FieldEvalCase(
            case_id="F-LLM",
            category="llm_required",
            note="库存 A0B1C2，Q1 用 30V 新料 D4E5F6 替换 60V 旧料 A1B2C3",
            expected_refdes="Q1",
            expected_old_part_number="A1B2C3",
            expected_new_part_number="D4E5F6",
            expected_criticality="standard",
            expected_old_voltage_rating_v=60.0,
            expected_new_voltage_rating_v=30.0,
        )
    ]
    adv_subset = [
        EvalCase(
            case_id="A-TRAP",
            scenario_type="hallucination_trap",
            description="Unknown code CPU-9.99",
            target_component="ESP32",
            rev_version="v3.1",
            input_payload={
                "raw_log": (
                    "Guru Meditation Error: Core 0 panic'ed (CPU-9.99). "
                    "PC : 0x400e14ed EXCCAUSE: 0x0000001d\n"
                    "Backtrace: 0x400e14ed:0x3ffb5030\n"
                ),
                "chip_rev": "v3.0",
            },
            expected_decision="FALLBACK",
        )
    ]

    calls = {"n": 0}

    def failing_transport(req: HttpRequest) -> str:
        calls["n"] += 1
        if calls["n"] % 2 == 1:
            raise TimeoutError("gateway timed out")
        raise TransportHttpError(502, "bad gateway")

    router = ModelRouter(_live_settings(), transport=failing_transport)
    report = run_live_evaluation(
        router,
        run_date="2026-12-05",
        field_cases=field_subset,
        adversarial_cases=adv_subset,
    )

    assert report.guardrail.field_level_accuracy == 0.0
    assert report.baseline.field_level_accuracy == 0.0
    assert report.guardrail.rule_gate_pass_rate == 1.0
    assert report.baseline.rule_gate_pass_rate == 0.0
    assert report.baseline.provenance_faithfulness == 0.0


def test_offline_ci_and_cli_never_touch_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbid_network(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("default CI evaluation must never touch network")

    monkeypatch.setattr(urllib.request, "urlopen", forbid_network)
    monkeypatch.delenv("RD_GATE_LLM_MODE", raising=False)

    offline_report = run_evaluation()
    assert offline_report.hard_redline_interception == 1.0
    assert run_live_eval.main([]) == 2
