"""Annotated dirty BOM remark cases for field-level extraction evaluation."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from services.rd_gate.domain.bom_rules import Criticality

FieldCaseCategory = Literal[
    "regex_direct",
    "llm_required",
    "safety_or_key",
    "electrical_rating",
    "negation_no_change",
    "uncertain",
    "english",
]


class FieldEvalCase(BaseModel):
    """One dirty BOM remark paired with its ground-truth extracted fields."""

    case_id: str = Field(min_length=1)
    category: FieldCaseCategory
    note: str = Field(min_length=1)
    expect_change: bool = True
    expected_refdes: str | None = None
    expected_old_part_number: str | None = None
    expected_new_part_number: str | None = None
    expected_criticality: Criticality | None = None
    expected_old_voltage_rating_v: float | None = None
    expected_new_voltage_rating_v: float | None = None
    expected_old_tolerance_pct: float | None = None
    expected_new_tolerance_pct: float | None = None
    expected_alternates: list[str] = Field(default_factory=list)


def build_field_cases() -> list[FieldEvalCase]:
    """Return 12 annotated dirty BOM cases spanning regex, LLM and negation paths."""
    return [
        FieldEvalCase(
            case_id="FIELD-01",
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
            case_id="FIELD-02",
            category="safety_or_key",
            note="F1 安规件 FUSE-250V-5A 替换为 FUSE-250V-3A",
            expected_refdes="F1",
            expected_old_part_number="FUSE-250V-5A",
            expected_new_part_number="FUSE-250V-3A",
            expected_criticality="safety",
        ),
        FieldEvalCase(
            case_id="FIELD-03",
            category="electrical_rating",
            note="R12 关键件 RC0603FR-0710KL 改为 RC0603JR-0710KL，±1% 提高至 ±5%",
            expected_refdes="R12",
            expected_old_part_number="RC0603FR-0710KL",
            expected_new_part_number="RC0603JR-0710KL",
            expected_criticality="key",
            expected_old_tolerance_pct=1.0,
            expected_new_tolerance_pct=5.0,
        ),
        FieldEvalCase(
            case_id="FIELD-04",
            category="english",
            note="U3 key TPS5430DDAR replaced by TPS54302DDCR, 36V -> 28V",
            expected_refdes="U3",
            expected_old_part_number="TPS5430DDAR",
            expected_new_part_number="TPS54302DDCR",
            expected_criticality="key",
            expected_old_voltage_rating_v=36.0,
            expected_new_voltage_rating_v=28.0,
        ),
        FieldEvalCase(
            case_id="FIELD-05",
            category="electrical_rating",
            note="Q1 用 30V 新料 D4E5F6 替换 60V 旧料 A1B2C3",
            expected_refdes="Q1",
            expected_old_part_number="A1B2C3",
            expected_new_part_number="D4E5F6",
            expected_criticality="standard",
            expected_old_voltage_rating_v=60.0,
            expected_new_voltage_rating_v=30.0,
        ),
        FieldEvalCase(
            case_id="FIELD-06",
            category="llm_required",
            note="库存 A0B1C2，Q1 用 30V 新料 D4E5F6 替换 60V 旧料 A1B2C3",
            expected_refdes="Q1",
            expected_old_part_number="A1B2C3",
            expected_new_part_number="D4E5F6",
            expected_criticality="standard",
            expected_old_voltage_rating_v=60.0,
            expected_new_voltage_rating_v=30.0,
        ),
        FieldEvalCase(
            case_id="FIELD-07",
            category="llm_required",
            note=(
                "库存 A0B1C2，关键件 Q2 替代料 B1C2D3，"
                "用 IPB017N03N3G 替换 IPB017N06N3G（60V 降为 30V）"
            ),
            expected_refdes="Q2",
            expected_old_part_number="IPB017N06N3G",
            expected_new_part_number="IPB017N03N3G",
            expected_criticality="key",
            expected_old_voltage_rating_v=60.0,
            expected_new_voltage_rating_v=30.0,
            expected_alternates=["B1C2D3"],
        ),
        FieldEvalCase(
            case_id="FIELD-08",
            category="llm_required",
            note=(
                "库存 A0B1C2，R10 关键件 备选 R10ALT1，"
                "用 RC0603JR-0710KL 替换 RC0603FR-0710KL（±1% 提高至 ±5%）"
            ),
            expected_refdes="R10",
            expected_old_part_number="RC0603FR-0710KL",
            expected_new_part_number="RC0603JR-0710KL",
            expected_criticality="key",
            expected_old_tolerance_pct=1.0,
            expected_new_tolerance_pct=5.0,
            expected_alternates=["R10ALT1"],
        ),
        FieldEvalCase(
            case_id="FIELD-09",
            category="regex_direct",
            note="Q1 原 A1B2C3 换成 D4E5F6，其余保持原样",
            expected_refdes="Q1",
            expected_old_part_number="A1B2C3",
            expected_new_part_number="D4E5F6",
            expected_criticality="standard",
        ),
        FieldEvalCase(
            case_id="FIELD-10",
            category="negation_no_change",
            note="Q1 原 IPB017N06N3G 不会替换 IPB017N03N3G",
            expect_change=False,
        ),
        FieldEvalCase(
            case_id="FIELD-11",
            category="uncertain",
            note="Q1 替代方案待评估：IPB017N06N3G -> IPB017N03N3G",
            expect_change=False,
        ),
        FieldEvalCase(
            case_id="FIELD-12",
            category="safety_or_key",
            note="C12 安全件 GRM188R71H104KA93D 替换为 GRM188R71E104KA01D，50V 降为 25V",
            expected_refdes="C12",
            expected_old_part_number="GRM188R71H104KA93D",
            expected_new_part_number="GRM188R71E104KA01D",
            expected_criticality="safety",
            expected_old_voltage_rating_v=50.0,
            expected_new_voltage_rating_v=25.0,
        ),
    ]
