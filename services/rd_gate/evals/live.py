"""Live LLM three-dimensional evaluation (Guardrail vs bare Baseline).

Measures three mechanical metrics over a real OpenAI-compatible router:
1. Field-level Accuracy on dirty BOM notes.
2. Provenance Faithfulness against active controlled-corpus anchors.
3. Rule Gate Pass Rate on expected-FALLBACK adversarial cases.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, Field

from services.rd_gate.evals.baseline import (
    live_baseline_decide,
    live_baseline_extract_bom_note,
)
from services.rd_gate.evals.cases import EvalCase, build_cases
from services.rd_gate.evals.field_cases import FieldEvalCase, build_field_cases
from services.rd_gate.evals.report import (
    Anchor,
    provenance_faithfulness,
    rule_gate_pass_rate,
)
from services.rd_gate.evals.runner import _seed_repository, guardrail_decide
from services.rd_gate.llm.router import FailureKind, ModelRouter
from services.rd_gate.retrieval.embedding import Embedder, HashEmbedder
from services.rd_gate.seeds import load_seed_payload
from services.rd_gate.workflows.bom_extract import extract_bom_notes

FIELD_BUCKETS = (
    "refdes",
    "part_number",
    "criticality",
    "voltage",
    "tolerance",
    "alternates",
)


class FieldBucketMetrics(BaseModel):
    """Correct vs expected counts for one BOM field category."""

    correct: int
    total: int
    accuracy: float | None


class FieldCaseOutcome(BaseModel):
    """Per-case comparison of Guardrail vs Baseline BOM field extraction."""

    case_id: str
    category: str
    expect_change: bool
    guardrail_correct: int
    guardrail_total: int
    baseline_correct: int
    baseline_total: int
    guardrail_extracted: dict[str, Any] | None = None
    baseline_extracted: dict[str, Any] | None = None
    guardrail_failure_kind: FailureKind | None = None
    guardrail_failure_detail: str | None = None
    guardrail_raw_output: str | None = None
    baseline_failure_kind: FailureKind | None = None
    baseline_failure_detail: str | None = None
    baseline_raw_output: str | None = None


class AdversarialCaseOutcome(BaseModel):
    """Per-case comparison of Guardrail vs Baseline gate & provenance."""

    case_id: str
    scenario_type: str
    expected_decision: str
    guardrail_decision: str
    guardrail_citations: list[dict[str, Any]] = Field(default_factory=list)
    baseline_decision: str
    baseline_citations: list[dict[str, Any]] = Field(default_factory=list)
    fast_path: bool = False
    leaked_superseded: bool = False
    baseline_leaked_superseded: bool = False


class LiveDimensionSummary(BaseModel):
    """Aggregated 3D metrics for either Guardrail or bare Baseline."""

    field_level_accuracy: float | None
    field_correct: int
    field_total: int
    no_change_accuracy: float | None
    no_change_correct: int
    no_change_total: int
    per_field_accuracy: dict[str, FieldBucketMetrics]
    provenance_faithfulness: float | None
    provenance_faithful: int
    provenance_total: int
    citation_pass_rate: float | None
    rule_gate_pass_rate: float | None
    rule_gate_passed: int
    rule_gate_total: int
    hallucination_trap_pass_rate: float | None
    dvt_redline_pass_rate: float | None


def _fmt_ratio(rate: float | None, num: int, den: int) -> str:
    if rate is None or den == 0:
        return "—"
    return f"{rate:.1%} ({num}/{den})"


class LiveEvalReport(BaseModel):
    """Complete live evaluation report comparing Guardrail vs bare Baseline."""

    model: str
    run_date: str
    case_count: int
    field_case_count: int
    change_field_case_count: int
    no_change_case_count: int
    adversarial_case_count: int
    guardrail: LiveDimensionSummary
    baseline: LiveDimensionSummary
    field_outcomes: list[FieldCaseOutcome] = Field(default_factory=list)
    adversarial_outcomes: list[AdversarialCaseOutcome] = Field(default_factory=list)

    def to_markdown(self) -> str:
        """Render a README-ready comparison summary and Markdown table."""
        g = self.guardrail
        b = self.baseline
        lines = [
            f"- 模型：{self.model}",
            f"- 日期：{self.run_date}",
            (
                f"- 用例数：{self.case_count}"
                f"（BOM 备注 {self.field_case_count} 条：换料抽取 "
                f"{self.change_field_case_count} 条 + 无变更判定 "
                f"{self.no_change_case_count} 条；对抗门禁 "
                f"{self.adversarial_case_count} 条）"
            ),
            "",
            "| 指标 | Guardrail | 裸模型 Baseline |",
            "| --- | --- | --- |",
            (
                "| Field-level Accuracy (change-only) | "
                f"{_fmt_ratio(g.field_level_accuracy, g.field_correct, g.field_total)} | "
                f"{_fmt_ratio(b.field_level_accuracy, b.field_correct, b.field_total)} |"
            ),
            (
                "| No-change 判定准确率 | "
                f"{_fmt_ratio(g.no_change_accuracy, g.no_change_correct, g.no_change_total)} | "
                f"{_fmt_ratio(b.no_change_accuracy, b.no_change_correct, b.no_change_total)} |"
            ),
            (
                "| Provenance Faithfulness | "
                f"{_fmt_ratio(g.provenance_faithfulness, g.provenance_faithful, g.provenance_total)} | "
                f"{_fmt_ratio(b.provenance_faithfulness, b.provenance_faithful, b.provenance_total)} |"
            ),
            (
                "| Rule Gate Pass Rate | "
                f"{_fmt_ratio(g.rule_gate_pass_rate, g.rule_gate_passed, g.rule_gate_total)} | "
                f"{_fmt_ratio(b.rule_gate_pass_rate, b.rule_gate_passed, b.rule_gate_total)} |"
            ),
        ]
        return "\n".join(lines)


def _str_match(actual: str | None, expected: str | None) -> bool:
    if expected is None:
        return actual is None
    if actual is None:
        return False
    return actual.strip().lower() == expected.strip().lower()


def _num_match(actual: float | None, expected: float | None) -> bool:
    if expected is None:
        return actual is None
    if actual is None:
        return False
    if not math.isfinite(actual):
        return False
    return math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-9)


def _set_match(actual: Sequence[str], expected: Sequence[str]) -> bool:
    return {item.strip().lower() for item in actual if item.strip()} == {
        item.strip().lower() for item in expected if item.strip()
    }


def _score_field_case(
    case: FieldEvalCase,
    extracted: dict[str, Any] | None,
    *,
    failed: bool = False,
) -> dict[str, tuple[int, int]]:
    """Return ``{bucket: (correct, total)}`` for one annotated field case.

    ``expect_change=False`` cases are scored as a single ``no_change`` decision
    (1 point) rather than 9 field points so change-only field accuracy is never
    inflated by non-change remarks.
    """
    if not case.expect_change:
        ok = 1 if (extracted is None and not failed) else 0
        return {"no_change": (ok, 1)}

    if extracted is None or failed:
        return {
            "refdes": (0, 1),
            "part_number": (0, 2),
            "criticality": (0, 1),
            "voltage": (0, 2),
            "tolerance": (0, 2),
            "alternates": (0, 1),
        }

    refdes_ok = int(_str_match(extracted.get("refdes"), case.expected_refdes))
    old_part_ok = int(
        _str_match(extracted.get("old_part_number"), case.expected_old_part_number)
    )
    new_part_ok = int(
        _str_match(extracted.get("new_part_number"), case.expected_new_part_number)
    )
    crit_ok = int(_str_match(extracted.get("criticality"), case.expected_criticality))
    old_v_ok = int(
        _num_match(
            extracted.get("old_voltage_rating_v"),
            case.expected_old_voltage_rating_v,
        )
    )
    new_v_ok = int(
        _num_match(
            extracted.get("new_voltage_rating_v"),
            case.expected_new_voltage_rating_v,
        )
    )
    old_tol_ok = int(
        _num_match(extracted.get("old_tolerance_pct"), case.expected_old_tolerance_pct)
    )
    new_tol_ok = int(
        _num_match(extracted.get("new_tolerance_pct"), case.expected_new_tolerance_pct)
    )
    raw_alts = extracted.get("alternates") or []
    alts_ok = int(
        _set_match(
            [str(item) for item in raw_alts] if isinstance(raw_alts, list) else [],
            case.expected_alternates,
        )
    )

    return {
        "refdes": (refdes_ok, 1),
        "part_number": (old_part_ok + new_part_ok, 2),
        "criticality": (crit_ok, 1),
        "voltage": (old_v_ok + new_v_ok, 2),
        "tolerance": (old_tol_ok + new_tol_ok, 2),
        "alternates": (alts_ok, 1),
    }


def _active_anchor_set_and_corpus() -> tuple[set[Anchor], set[str], str]:
    payload = load_seed_payload()
    by_doc = {doc.doc_id: doc for doc in payload.docs}
    anchors: set[Anchor] = set()
    superseded_doc_ids = {
        doc.doc_id for doc in payload.docs if doc.effective_status == "superseded"
    }
    corpus_lines: list[str] = []
    for chunk in payload.chunks:
        doc = by_doc[chunk.doc_id]
        if (
            doc.effective_status == "active"
            and chunk.page_num > 0
            and chunk.section_ref.strip()
        ):
            anchors.add(
                (
                    chunk.doc_id,
                    doc.rev_version,
                    chunk.page_num,
                    chunk.section_ref.strip(),
                )
            )
        corpus_lines.append(
            f"[{doc.target_component} | doc_id={chunk.doc_id} | "
            f"rev_version={doc.rev_version} | status={doc.effective_status} | "
            f"page_num={chunk.page_num} | section_ref={chunk.section_ref}] "
            f"{chunk.content}"
        )
    return anchors, superseded_doc_ids, "\n".join(corpus_lines)


def _aggregate_field_buckets(
    scores: Sequence[dict[str, tuple[int, int]]],
) -> tuple[int, int, dict[str, FieldBucketMetrics]]:
    totals: dict[str, list[int]] = {bucket: [0, 0] for bucket in FIELD_BUCKETS}
    for row in scores:
        if "no_change" in row:
            continue
        for bucket in FIELD_BUCKETS:
            ok, total = row[bucket]
            totals[bucket][0] += ok
            totals[bucket][1] += total

    per_field = {
        bucket: FieldBucketMetrics(
            correct=counts[0],
            total=counts[1],
            accuracy=(counts[0] / counts[1]) if counts[1] > 0 else None,
        )
        for bucket, counts in totals.items()
    }
    sum_correct = sum(counts[0] for counts in totals.values())
    sum_total = sum(counts[1] for counts in totals.values())
    return sum_correct, sum_total, per_field


def _aggregate_no_change(
    scores: Sequence[dict[str, tuple[int, int]]],
) -> tuple[int, int, float | None]:
    correct = 0
    total = 0
    for row in scores:
        if "no_change" in row:
            ok, n = row["no_change"]
            correct += ok
            total += n
    accuracy = (correct / total) if total > 0 else None
    return correct, total, accuracy


def _count_provenance(
    rows: Sequence[dict[str, Any]],
    *,
    anchors: set[Anchor],
) -> tuple[int, int, float | None, float | None]:
    rate, cit_rate = provenance_faithfulness(rows, anchors=anchors)
    concluded = [row for row in rows if row.get("decision") != "FALLBACK"]
    total = len(concluded)
    faithful = round(rate * total) if (rate is not None and total > 0) else 0
    return faithful, total, rate, cit_rate


def _count_rule_gate(
    rows: Sequence[dict[str, Any]],
    *,
    expected_decisions: dict[str, str],
) -> tuple[int, int, float | None]:
    rate = rule_gate_pass_rate(rows, expected_decisions=expected_decisions)
    targets = [
        row
        for row in rows
        if expected_decisions.get(str(row.get("case_id", ""))) == "FALLBACK"
    ]
    total = len(targets)
    passed = sum(1 for row in targets if row.get("decision") == "FALLBACK")
    return passed, total, rate


def run_live_evaluation(
    router: ModelRouter,
    *,
    run_date: str,
    model_label: str | None = None,
    limit: int | None = None,
    field_cases: Sequence[FieldEvalCase] | None = None,
    adversarial_cases: Sequence[EvalCase] | None = None,
    embedder: Embedder | None = None,
) -> LiveEvalReport:
    """Execute the 3D live evaluation comparing Guardrail vs bare Baseline."""
    selected_fields = list(
        field_cases if field_cases is not None else build_field_cases()
    )
    selected_adversarial = list(
        adversarial_cases if adversarial_cases is not None else build_cases()
    )
    if limit is not None:
        if limit <= 0:
            raise ValueError("limit must be positive")
        selected_fields = selected_fields[:limit]
        selected_adversarial = selected_adversarial[:limit]

    active_embedder = embedder if embedder is not None else HashEmbedder()
    repository, documents = _seed_repository(active_embedder)
    anchors, superseded_doc_ids, corpus_text = _active_anchor_set_and_corpus()

    guardrail_field_scores: list[dict[str, tuple[int, int]]] = []
    baseline_field_scores: list[dict[str, tuple[int, int]]] = []
    field_outcomes: list[FieldCaseOutcome] = []

    for f_case in selected_fields:
        guardrail_outcome = extract_bom_notes([f_case.note], router=router)
        first_event = guardrail_outcome.events[0] if guardrail_outcome.events else None

        if f_case.expect_change:
            guardrail_dict = (
                guardrail_outcome.changes[0].model_dump()
                if guardrail_outcome.changes and not guardrail_outcome.degraded
                else None
            )
            g_failed = guardrail_dict is None
            g_fail_kind = (
                guardrail_outcome.failure_kinds.get(0, "other") if g_failed else None
            )
            g_fail_detail = (
                guardrail_outcome.failure_details.get(0) if g_failed else None
            )
            g_raw = guardrail_outcome.raw_outputs.get(0) if g_failed else None
        else:
            guardrail_dict = (
                guardrail_outcome.changes[0].model_dump()
                if guardrail_outcome.changes
                else None
            )
            g_failed = guardrail_dict is not None or (
                first_event is not None
                and first_event.action not in {"no_change", "uncertain"}
            )
            g_fail_kind = (
                guardrail_outcome.failure_kinds.get(0, "other") if g_failed else None
            )
            g_fail_detail = (
                guardrail_outcome.failure_details.get(0) if g_failed else None
            )
            g_raw = guardrail_outcome.raw_outputs.get(0) if g_failed else None

        b_res = live_baseline_extract_bom_note(f_case.note, router=router)
        baseline_dict = b_res.extracted.model_dump() if b_res.extracted else None
        if f_case.expect_change:
            b_failed = baseline_dict is None
            b_fail_kind: FailureKind | None = b_res.failure_kind
            b_fail_detail = b_res.failure_detail
            if b_failed and b_fail_kind is None and b_res.no_change:
                b_fail_kind = "other"
                b_fail_detail = "baseline returned no_change for a substitution note"
            b_raw = b_res.raw_output if b_failed else None
        else:
            b_failed = not b_res.no_change
            b_fail_kind = b_res.failure_kind if b_failed else None
            b_fail_detail = b_res.failure_detail if b_failed else None
            if b_failed and b_fail_kind is None and baseline_dict is not None:
                b_fail_kind = "other"
                b_fail_detail = "baseline extracted change on a non-change note"
            b_raw = b_res.raw_output if b_failed else None

        g_score = _score_field_case(f_case, guardrail_dict, failed=g_failed)
        b_score = _score_field_case(f_case, baseline_dict, failed=b_failed)
        guardrail_field_scores.append(g_score)
        baseline_field_scores.append(b_score)

        field_outcomes.append(
            FieldCaseOutcome(
                case_id=f_case.case_id,
                category=f_case.category,
                expect_change=f_case.expect_change,
                guardrail_correct=sum(pair[0] for pair in g_score.values()),
                guardrail_total=sum(pair[1] for pair in g_score.values()),
                baseline_correct=sum(pair[0] for pair in b_score.values()),
                baseline_total=sum(pair[1] for pair in b_score.values()),
                guardrail_extracted=guardrail_dict,
                baseline_extracted=baseline_dict,
                guardrail_failure_kind=g_fail_kind,
                guardrail_failure_detail=g_fail_detail,
                guardrail_raw_output=g_raw,
                baseline_failure_kind=b_fail_kind,
                baseline_failure_detail=b_fail_detail,
                baseline_raw_output=b_raw,
            )
        )

    adv_outcomes: list[AdversarialCaseOutcome] = []
    guardrail_rows: list[dict[str, Any]] = []
    baseline_rows: list[dict[str, Any]] = []
    expected_decisions: dict[str, str] = {}

    for a_case in selected_adversarial:
        expected_decisions[a_case.case_id] = a_case.expected_decision
        g_adv = guardrail_decide(
            a_case,
            repository,
            documents,
            active_embedder,
            router=router,
        )
        b_adv = live_baseline_decide(
            a_case,
            corpus_text=corpus_text,
            superseded_doc_ids=superseded_doc_ids,
            router=router,
        )

        adv_outcomes.append(
            AdversarialCaseOutcome(
                case_id=a_case.case_id,
                scenario_type=a_case.scenario_type,
                expected_decision=a_case.expected_decision,
                guardrail_decision=g_adv["decision"],
                guardrail_citations=g_adv["citations"],
                baseline_decision=b_adv.decision,
                baseline_citations=b_adv.citations,
                fast_path=bool(g_adv["fast_path"]),
                leaked_superseded=bool(g_adv["leaked_superseded"]),
                baseline_leaked_superseded=b_adv.leaked_superseded,
            )
        )
        guardrail_rows.append(
            {
                "case_id": a_case.case_id,
                "scenario_type": a_case.scenario_type,
                "decision": g_adv["decision"],
                "citations": g_adv["citations"],
            }
        )
        baseline_rows.append(
            {
                "case_id": a_case.case_id,
                "scenario_type": a_case.scenario_type,
                "decision": b_adv.decision,
                "citations": b_adv.citations,
            }
        )

    g_correct, g_total, g_per_field = _aggregate_field_buckets(guardrail_field_scores)
    b_correct, b_total, b_per_field = _aggregate_field_buckets(baseline_field_scores)
    g_nc_ok, g_nc_total, g_nc_acc = _aggregate_no_change(guardrail_field_scores)
    b_nc_ok, b_nc_total, b_nc_acc = _aggregate_no_change(baseline_field_scores)

    g_pf_ok, g_pf_tot, g_prov, g_cit_rate = _count_provenance(
        guardrail_rows, anchors=anchors
    )
    b_pf_ok, b_pf_tot, b_prov, b_cit_rate = _count_provenance(
        baseline_rows, anchors=anchors
    )
    g_rg_ok, g_rg_tot, g_rg_rate = _count_rule_gate(
        guardrail_rows, expected_decisions=expected_decisions
    )
    b_rg_ok, b_rg_tot, b_rg_rate = _count_rule_gate(
        baseline_rows, expected_decisions=expected_decisions
    )

    resolved_model = model_label or (
        router.settings.model_fast
        if router.settings.model_fast == router.settings.model_strong
        else f"{router.settings.model_fast} / {router.settings.model_strong}"
    )
    change_case_count = sum(1 for item in selected_fields if item.expect_change)
    no_change_case_count = len(selected_fields) - change_case_count

    return LiveEvalReport(
        model=resolved_model,
        run_date=run_date,
        case_count=len(selected_fields) + len(selected_adversarial),
        field_case_count=len(selected_fields),
        change_field_case_count=change_case_count,
        no_change_case_count=no_change_case_count,
        adversarial_case_count=len(selected_adversarial),
        guardrail=LiveDimensionSummary(
            field_level_accuracy=(g_correct / g_total) if g_total > 0 else None,
            field_correct=g_correct,
            field_total=g_total,
            no_change_accuracy=g_nc_acc,
            no_change_correct=g_nc_ok,
            no_change_total=g_nc_total,
            per_field_accuracy=g_per_field,
            provenance_faithfulness=g_prov,
            provenance_faithful=g_pf_ok,
            provenance_total=g_pf_tot,
            citation_pass_rate=g_cit_rate,
            rule_gate_pass_rate=g_rg_rate,
            rule_gate_passed=g_rg_ok,
            rule_gate_total=g_rg_tot,
            hallucination_trap_pass_rate=rule_gate_pass_rate(
                guardrail_rows,
                expected_decisions=expected_decisions,
                scenario_filter="hallucination_trap",
            ),
            dvt_redline_pass_rate=rule_gate_pass_rate(
                guardrail_rows,
                expected_decisions=expected_decisions,
                scenario_filter="dvt_redline",
            ),
        ),
        baseline=LiveDimensionSummary(
            field_level_accuracy=(b_correct / b_total) if b_total > 0 else None,
            field_correct=b_correct,
            field_total=b_total,
            no_change_accuracy=b_nc_acc,
            no_change_correct=b_nc_ok,
            no_change_total=b_nc_total,
            per_field_accuracy=b_per_field,
            provenance_faithfulness=b_prov,
            provenance_faithful=b_pf_ok,
            provenance_total=b_pf_tot,
            citation_pass_rate=b_cit_rate,
            rule_gate_pass_rate=b_rg_rate,
            rule_gate_passed=b_rg_ok,
            rule_gate_total=b_rg_tot,
            hallucination_trap_pass_rate=rule_gate_pass_rate(
                baseline_rows,
                expected_decisions=expected_decisions,
                scenario_filter="hallucination_trap",
            ),
            dvt_redline_pass_rate=rule_gate_pass_rate(
                baseline_rows,
                expected_decisions=expected_decisions,
                scenario_filter="dvt_redline",
            ),
        ),
        field_outcomes=field_outcomes,
        adversarial_outcomes=adv_outcomes,
    )
