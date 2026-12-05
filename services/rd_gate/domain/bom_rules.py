"""Dirty-BOM normalisation and electrical tolerance hard rules.

Real NPI BOMs arrive as inconsistent CSV exports or free-text remarks. This
module extracts the fields that matter for release gating with deterministic
regular expressions — no model is involved — and judges part substitutions
against criticality and electrical tolerance.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, Field

from services.rd_gate.domain.dvt_rules import RuleHit

Criticality = Literal["standard", "key", "safety"]

_REFDES_RE = re.compile(r"^\s*([A-Z]{1,3}\d{1,4})\b")
_NOTE_REFDES_RE = re.compile(r"(?<![A-Za-z0-9-])([A-Z]{1,3}\d{1,4})(?![A-Za-z0-9-])")
# A manufacturer part number always carries at least one digit; a bare word such
# as "MOSFET" is a description, not a part number.
_PART_RE = re.compile(r"\b(?=[A-Z0-9._/-]*\d)([A-Z0-9][A-Z0-9._/-]{5,})\b")
_CANDIDATE_PART_RE = re.compile(
    r"(?<![A-Za-z0-9._/-])"
    r"(?=[A-Za-z0-9._/-]*[A-Z])"
    r"(?=[A-Za-z0-9._/-]*\d)"
    r"(?=[A-Za-z0-9._/-]{6,})"
    r"([A-Z0-9](?:[A-Z0-9._/]|-(?!>))*[A-Z0-9])"
    r"(?![A-Za-z0-9._/-])"
)
_VOLTAGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*V\b", re.IGNORECASE)
_NOTE_VOLTAGE_RE = re.compile(
    r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*V(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_PACKAGE_RE = re.compile(
    r"\b(TO-\d{2,3}|SOT-\d{2,3}|SOIC-\d{1,2}|QFN-?\d{1,2}|TQFP-?\d{2}|BGA-?\d{2,3}|"
    r"\d{4})\b"
)
_CRITICALITY_RE = re.compile(
    r"(?P<nonstd>\bnon[-\s]+standard\b)|"
    r"(?P<neg>\b(?:non[-\s]+|not\s+(?:a\s+)?))?\b(?P<term>safety|key)\b|"
    r"(?P<stdneg>\bnot\s+(?:a\s+)?)\b(?P<stdterm>standard)\b",
    re.IGNORECASE,
)
_CJK_CRITICALITY_RE = re.compile(
    r"(?P<nonstd>非标件|非标)|"
    r"(?P<neg>非|不是|不属于|并非|不算|不属)\s*"
    r"(?P<negterm>安规件|安规|安全元器件|安全器件|安全件|安全|关键件|关键|普通件|普通)|"
    r"(?P<term>安规件|安规|安全元器件|安全器件|安全件|关键件|关键|普通件|普通)"
)
_NON_CRITICALITY_SAFETY_COMPOUNDS_RE = re.compile(
    r"安全库存|安全性|安全距离|安全系数|安全余量|安全规范|安全测试"
)
_TOLERANCE_RE = re.compile(r"±\s*(\d+(?:\.\d+)?)\s*%")
_NOTE_TOLERANCE_RE = re.compile(r"(?:±|\+/-)\s*(\d+(?:\.\d+)?)\s*%")
_CHANGE_INTENT_RE = re.compile(
    r"换成|换为|替换为|替换成|替换|替代为|替代成|替代|改为|改成|变更为|顶替|顶料|"
    r"\breplaced?\s+(?:by|with)\b|\breplaces?\b|\breplacing\b|->|→|=>",
    re.IGNORECASE,
)
_SAFE_NEGATION_WORDS_RE = re.compile(r"不锈钢|不含铅|不合格|不良|不同|不断|没有问题")
_NO_CHANGE_PHRASE_RE = re.compile(
    r"(?:无需|不用|不必|不要|并未|没有|暂不|暂无|切勿|严禁|禁止|不可|不能|"
    r"不会|不再|未曾|不需要|不打算)[一-鿿\s]{0,3}$|"
    r"\b(?:do\s+not|don't|will\s+not|won't|not|never|no|without)"
    r"(?:\s+be(?:ing)?)?\s*$",
    re.IGNORECASE,
)
_NO_CHANGE_SHORT_RE = re.compile(r"(?:不|没|未|无|勿|别)[一-鿿\s]{0,2}$")
_NO_CHANGE_STANDALONE_RE = re.compile(
    r"仍用原料|仍使用原|沿用原|保持原|维持原|维持原状|不作变更|未变更|无变更|不替换|无需替换"
)
_UNCERTAIN_CLAUSE_RE = re.compile(
    r"待确认|需确认|待定|待评估|尚未|待评审|是否|可能|或许|也许|如果|假如|假设|"
    r"(?<![一-鿿])若(?!干)|"
    r"\b(?:whether|if|may|might|could|pending)\b",
    re.IGNORECASE,
)
_CLAUSE_SPLIT_RE = re.compile(r"[,;，；。！？\n]")
_INSTRUMENTAL_PREFIX_RE = re.compile(
    r"(?<![一-鿿])(?:改用|采用|使用|用|以|拿)"
    r"(?:\s*(?:\d+(?:\.\d+)?\s*[Vv]|(?:±|\+/-)?\s*\d+(?:\.\d+)?\s*%|"
    r"新料|新器件|新件|新|替代料|料号|器件|的|[：:]))*\s*$"
)
_NEW_TO_OLD_BETWEEN_RE = re.compile(
    r"(?:替换掉?|替代|取代|顶替|顶料)(?![为成])|\breplaces\b|\breplacing\b",
    re.IGNORECASE,
)
_OLD_TO_NEW_BETWEEN_RE = re.compile(
    r"换成|换为|替换为|替换成|替代为|替代成|改为|改成|变更为|变为|变成|"
    r"\breplaced\s+(?:by|with)\b|->|→|=>",
    re.IGNORECASE,
)
_ARROW_RE = re.compile(
    r"->|→|=>|换成|改为|改成|"
    r"降为|降至|降到|降低为|降低至|降低到|下降到|下降至|"
    r"升为|升至|升到|提高为|提高至|提高到|上升至|增高至"
)

_CRITICALITY_ALIASES: dict[str, Criticality] = {
    "安规件": "safety",
    "安规": "safety",
    "安全元器件": "safety",
    "安全器件": "safety",
    "安全件": "safety",
    "关键件": "key",
    "关键": "key",
    "普通件": "standard",
    "普通": "standard",
    "非标件": "standard",
    "非标": "standard",
}

NoteClassification = Literal["change", "no_change", "uncertain", "unparseable"]


class BomChangeItem(BaseModel):
    """A single part substitution in a BOM diff."""

    refdes: str = Field(min_length=1)
    criticality: Criticality = "standard"
    old_part_number: str = Field(min_length=1)
    new_part_number: str = Field(min_length=1)
    alternates: list[str] = Field(default_factory=list)
    old_voltage_rating_v: float | None = None
    new_voltage_rating_v: float | None = None
    old_tolerance_pct: float | None = None
    new_tolerance_pct: float | None = None


class BomNoteParseResult(BaseModel):
    """Deterministic parse outcome for free-text BOM remarks."""

    changes: list[BomChangeItem] = Field(default_factory=list)
    unresolved_indices: list[int] = Field(default_factory=list)
    resolved_by_index: dict[int, BomChangeItem] = Field(default_factory=dict)


class CriticalityResolution(BaseModel):
    """Deterministic criticality extraction outcome for a BOM remark."""

    status: Literal["none", "resolved", "ambiguous"]
    value: Criticality | None = None


def _normalise_criticality(token: str) -> Criticality | None:
    lowered = token.lower()
    if lowered == "safety":
        return "safety"
    if lowered == "key":
        return "key"
    if lowered == "standard":
        return "standard"
    alias = _CRITICALITY_ALIASES.get(token)
    return alias if alias in {"safety", "key", "standard"} else None


def _mask_spans(text: str, spans: Sequence[tuple[int, int]]) -> str:
    chars = list(text)
    for start, end in spans:
        for idx in range(start, end):
            chars[idx] = " "
    return "".join(chars)


def _candidate_part_matches(text: str) -> list[tuple[int, int, str]]:
    package_spans = [(m.start(), m.end()) for m in _PACKAGE_RE.finditer(text)]
    matches: list[tuple[int, int, str]] = []
    for match in _CANDIDATE_PART_RE.finditer(text):
        token = match.group(1)
        if _PACKAGE_RE.fullmatch(token):
            continue
        if any(
            match.start() >= p_start and match.end() <= p_end
            for p_start, p_end in package_spans
        ):
            continue
        matches.append((match.start(1), match.end(1), token))
    return matches


def extract_candidate_part_numbers(text: str) -> list[str]:
    """Extract candidate manufacturer part numbers in order of appearance."""
    return [token for _, _, token in _candidate_part_matches(text)]


def _mask_note_spans(text: str) -> str:
    part_matches = _candidate_part_matches(text)
    part_spans = [(start, end) for start, end, _ in part_matches]
    package_spans = [(m.start(), m.end()) for m in _PACKAGE_RE.finditer(text)]
    return _mask_spans(text, [*part_spans, *package_spans])


def extract_note_refdes(text: str) -> list[str]:
    """Extract unique refdes tokens outside part numbers and packages."""
    masked = _mask_note_spans(text)
    return list(dict.fromkeys(m.group(1) for m in _NOTE_REFDES_RE.finditer(masked)))


def extract_note_electrical_pairs(text: str) -> tuple[list[float], list[float]]:
    """Extract standalone voltage and tolerance values outside part numbers."""
    masked = _mask_note_spans(text)
    voltages = [float(m.group(1)) for m in _NOTE_VOLTAGE_RE.finditer(masked)]
    tolerances = [float(m.group(1)) for m in _NOTE_TOLERANCE_RE.finditer(masked)]
    return voltages, tolerances


def extract_note_electrical_matches(
    text: str,
) -> tuple[list[tuple[int, float]], list[tuple[int, float]]]:
    """Extract positioned voltage and tolerance matches outside part numbers."""
    masked = _mask_note_spans(text)
    voltages = [
        (m.start(), float(m.group(1))) for m in _NOTE_VOLTAGE_RE.finditer(masked)
    ]
    tolerances = [
        (m.start(), float(m.group(1))) for m in _NOTE_TOLERANCE_RE.finditer(masked)
    ]
    return voltages, tolerances


def second_part_end_offset(text: str) -> int:
    """Return end offset of the second candidate part number, or 0."""
    matches = _candidate_part_matches(text)
    return matches[1][1] if len(matches) >= 2 else 0


def _clause_prefix_before(text: str, pos: int) -> str:
    last_sep = -1
    for match in _CLAUSE_SPLIT_RE.finditer(text[:pos]):
        last_sep = match.end()
    return text[max(last_sep, 0) : pos]


def _has_no_change_prefix(clause_prefix: str) -> bool:
    cleaned = _SAFE_NEGATION_WORDS_RE.sub(
        lambda m: " " * len(m.group(0)), clause_prefix
    )
    tail = cleaned[-16:]
    if _NO_CHANGE_PHRASE_RE.search(tail):
        return True
    return bool(_NO_CHANGE_SHORT_RE.search(tail))


def _is_negated_or_uncertain_at(text: str, pos: int) -> bool:
    clause_prefix = _clause_prefix_before(text, pos)
    if _UNCERTAIN_CLAUSE_RE.search(clause_prefix):
        return True
    return _has_no_change_prefix(clause_prefix)


def _is_rating_arrow(text: str, pos: int) -> bool:
    return bool(re.search(r"(?:\d\s*[Vv]|\d\s*%)\s*$", text[:pos]))


def has_change_intent(text: str) -> bool:
    """Return True when the note expresses an affirmative part change."""
    if _UNCERTAIN_CLAUSE_RE.search(_mask_note_spans(text)):
        return False
    affirmative = False
    for match in _CHANGE_INTENT_RE.finditer(text):
        token = match.group(0)
        if _is_negated_or_uncertain_at(text, match.start()):
            continue
        if token in {"->", "→", "=>"}:
            if not _is_rating_arrow(text, match.start()):
                affirmative = True
            continue
        return True
    return affirmative


def classify_bom_note(note: str) -> NoteClassification:
    """Classify a BOM remark deterministically before or after LLM extraction."""
    if not isinstance(note, str) or not note.strip():
        return "unparseable"

    masked = _mask_note_spans(note)
    if _UNCERTAIN_CLAUSE_RE.search(masked):
        return "uncertain"

    affirmative_non_arrow = 0
    negated_non_arrow = 0
    affirmative_arrow = 0
    for match in _CHANGE_INTENT_RE.finditer(note):
        token = match.group(0)
        clause_prefix = _clause_prefix_before(note, match.start())
        is_negated = _has_no_change_prefix(clause_prefix)
        if token in {"->", "→", "=>"}:
            if not is_negated and not _is_rating_arrow(note, match.start()):
                affirmative_arrow += 1
        elif is_negated:
            negated_non_arrow += 1
        else:
            affirmative_non_arrow += 1

    if affirmative_non_arrow == 0:
        if negated_non_arrow > 0 or _NO_CHANGE_STANDALONE_RE.search(masked):
            return "no_change"
        if affirmative_arrow == 0:
            return "unparseable"

    if parse_bom_note(note) is not None:
        return "change"

    return "unparseable"


def resolve_note_criticality(text: str) -> CriticalityResolution:
    """Resolve criticality deterministically, rejecting negations and conflicts."""
    masked = _mask_note_spans(text)
    masked = _NON_CRITICALITY_SAFETY_COMPOUNDS_RE.sub(
        lambda m: " " * len(m.group(0)), masked
    )
    positive: set[Criticality] = set()
    negated: set[Criticality] = set()

    for match in _CRITICALITY_RE.finditer(masked):
        if match.group("nonstd"):
            positive.add("standard")
            continue
        if match.group("stdterm"):
            if match.group("stdneg"):
                negated.add("standard")
            else:
                positive.add("standard")
            continue
        term = match.group("term")
        if term is None:
            continue
        level = _normalise_criticality(term)
        if level is None:
            continue
        if match.group("neg"):
            negated.add(level)
        else:
            positive.add(level)

    for match in _CJK_CRITICALITY_RE.finditer(masked):
        if match.group("nonstd"):
            positive.add("standard")
            continue
        neg_term = match.group("negterm")
        if neg_term is not None:
            level = "safety" if neg_term == "安全" else _normalise_criticality(neg_term)
            if level is not None:
                negated.add(level)
            continue
        term = match.group("term")
        if term is None:
            continue
        level = _normalise_criticality(term)
        if level is None:
            continue
        positive.add(level)

    if negated or len(positive) > 1:
        return CriticalityResolution(status="ambiguous")
    if len(positive) == 1:
        return CriticalityResolution(status="resolved", value=next(iter(positive)))
    return CriticalityResolution(status="none")


def resolve_note_direction(
    note: str, a: str, b: str
) -> Literal["old_to_new", "new_to_old"] | None:
    """Resolve substitution direction between part tokens ``a`` and ``b`` in ``note``.

    Returns ``"old_to_new"`` when the note deterministically states ``a`` is
    replaced by ``b``, ``"new_to_old"`` when ``a`` replaces ``b``, and ``None``
    when either token is missing/duplicated or direction is ambiguous.
    """
    a_lower = a.strip().lower()
    b_lower = b.strip().lower()
    if not a_lower or not b_lower or a_lower == b_lower:
        return None

    spans_a: list[tuple[int, int]] = []
    spans_b: list[tuple[int, int]] = []
    for start, end, token in _candidate_part_matches(note):
        lowered = token.lower()
        if lowered == a_lower:
            spans_a.append((start, end))
        elif lowered == b_lower:
            spans_b.append((start, end))

    if len(spans_a) != 1 or len(spans_b) != 1:
        return None

    span_a = spans_a[0]
    span_b = spans_b[0]
    if span_a[0] < span_b[0]:
        return _resolve_part_direction(note, span_a, span_b)

    reversed_dir = _resolve_part_direction(note, span_b, span_a)
    if reversed_dir == "old_to_new":
        return "new_to_old"
    if reversed_dir == "new_to_old":
        return "old_to_new"
    return None


def _resolve_part_direction(
    note: str,
    first_span: tuple[int, int],
    second_span: tuple[int, int],
) -> Literal["old_to_new", "new_to_old"] | None:
    s0, e0 = first_span
    s1, _ = second_span
    before_first = _clause_prefix_before(note, s0)
    between = note[e0:s1]

    # Case 1: explicit old -> new passive/destination wording.
    old_to_new_match = _OLD_TO_NEW_BETWEEN_RE.search(between)
    if old_to_new_match is not None and not _has_no_change_prefix(
        _clause_prefix_before(note, e0 + old_to_new_match.start())
    ):
        return "old_to_new"

    # Case 2: "replace A with/by/to B"
    if re.search(r"\breplace\b", before_first, re.IGNORECASE) and re.search(
        r"\b(?:with|by|to)\b", between, re.IGNORECASE
    ):
        return "old_to_new"

    # Case 3: "X replaces Y" or "用/采用/使用/改用 X 替换/替代 Y" -> X is new, Y is old.
    if re.search(r"\breplaces\b|\breplacing\b", between, re.IGNORECASE):
        return "new_to_old"
    if _INSTRUMENTAL_PREFIX_RE.search(before_first) and _NEW_TO_OLD_BETWEEN_RE.search(
        between
    ):
        return "new_to_old"
    if (
        re.search(r"新料|新器件|新件", before_first)
        and _NEW_TO_OLD_BETWEEN_RE.search(between)
        and re.search(r"旧料|旧器件|旧件|原料|原器件", between)
    ):
        return "new_to_old"

    # Bare "替换"/"替代" without directional cues is ambiguous.
    return None


def _pair_values_by_direction(
    matches: list[tuple[int, float]],
    *,
    note: str,
    second_part_end: int,
    direction: Literal["old_to_new", "new_to_old"],
) -> tuple[float | None, float | None]:
    if len(matches) != 2:
        return None, None
    (pos0, val0), (pos1, val1) = matches
    if direction == "old_to_new":
        return val0, val1
    # If both values appear after the second part with an explicit transition
    # operator (e.g. "60V->30V"), keep old-to-new order on the pair.
    if pos0 >= second_part_end and _ARROW_RE.search(note[pos0:pos1]):
        return val0, val1
    return val1, val0


def _extract_active_refdes(note: str, masked: str) -> list[str]:
    """Collect refdes outside pure standalone no-change clauses."""
    clause_spans: list[tuple[int, int]] = []
    start = 0
    for match in _CLAUSE_SPLIT_RE.finditer(note):
        clause_spans.append((start, match.start()))
        start = match.end()
    clause_spans.append((start, len(note)))

    kept_spans: list[tuple[int, int]] = []
    for c_start, c_end in clause_spans:
        raw_clause = note[c_start:c_end]
        masked_clause = masked[c_start:c_end]
        if (
            _NO_CHANGE_STANDALONE_RE.search(masked_clause)
            and not _candidate_part_matches(raw_clause)
            and not has_change_intent(raw_clause)
        ):
            continue
        kept_spans.append((c_start, c_end))

    seen: list[str] = []
    for c_start, c_end in kept_spans:
        for m in _NOTE_REFDES_RE.finditer(masked, c_start, c_end):
            token = m.group(1)
            if token not in seen:
                seen.append(token)
    return seen


def parse_bom_note(note: str) -> BomChangeItem | None:
    """Deterministically parse a single BOM remark into a ``BomChangeItem``.

    Produces a change item if and only if a unique ``refdes``, affirmative
    change intent, unambiguous criticality (or none), and unambiguous old/new
    part order can be extracted without guessing. Optional voltage/tolerance
    pairs are attached only when exactly two values appear outside part
    numbers; otherwise they stay ``None``.
    """
    if not note.strip() or not has_change_intent(note):
        return None

    part_matches = _candidate_part_matches(note)
    part_numbers = [token for _, _, token in part_matches]
    if len(part_numbers) != 2 or part_numbers[0] == part_numbers[1]:
        return None

    direction = _resolve_part_direction(
        note,
        (part_matches[0][0], part_matches[0][1]),
        (part_matches[1][0], part_matches[1][1]),
    )
    if direction is None:
        return None

    part_spans = [(start, end) for start, end, _ in part_matches]
    package_spans = [(m.start(), m.end()) for m in _PACKAGE_RE.finditer(note)]
    masked = _mask_spans(note, [*part_spans, *package_spans])

    refdes_matches = _extract_active_refdes(note, masked)
    if len(refdes_matches) != 1:
        return None

    crit_resolution = resolve_note_criticality(note)
    if crit_resolution.status == "ambiguous":
        return None
    criticality: Criticality = (
        crit_resolution.value if crit_resolution.value is not None else "standard"
    )

    voltage_matches = [
        (m.start(), float(m.group(1))) for m in _NOTE_VOLTAGE_RE.finditer(masked)
    ]
    old_voltage, new_voltage = _pair_values_by_direction(
        voltage_matches,
        note=note,
        second_part_end=part_matches[1][1],
        direction=direction,
    )

    tolerance_matches = [
        (m.start(), float(m.group(1))) for m in _NOTE_TOLERANCE_RE.finditer(masked)
    ]
    old_tolerance, new_tolerance = _pair_values_by_direction(
        tolerance_matches,
        note=note,
        second_part_end=part_matches[1][1],
        direction=direction,
    )

    if direction == "old_to_new":
        old_part, new_part = part_numbers[0], part_numbers[1]
    else:
        old_part, new_part = part_numbers[1], part_numbers[0]

    return BomChangeItem(
        refdes=refdes_matches[0],
        criticality=criticality,
        old_part_number=old_part,
        new_part_number=new_part,
        old_voltage_rating_v=old_voltage,
        new_voltage_rating_v=new_voltage,
        old_tolerance_pct=old_tolerance,
        new_tolerance_pct=new_tolerance,
    )


def parse_bom_notes(notes: Sequence[str]) -> BomNoteParseResult:
    """Parse free-text BOM notes, separating resolved changes from unresolved ones."""
    changes: list[BomChangeItem] = []
    unresolved_indices: list[int] = []
    resolved_by_index: dict[int, BomChangeItem] = {}

    for index, note in enumerate(notes):
        parsed = parse_bom_note(note) if isinstance(note, str) else None
        if parsed is None:
            unresolved_indices.append(index)
        else:
            changes.append(parsed)
            resolved_by_index[index] = parsed

    return BomNoteParseResult(
        changes=changes,
        unresolved_indices=unresolved_indices,
        resolved_by_index=resolved_by_index,
    )


def extract_bom_fields(text: str) -> dict[str, object]:
    """Extract release-relevant BOM fields from a dirty CSV row or remark.

    Only fields that can be read deterministically are returned; anything the
    patterns cannot resolve is left absent rather than guessed.
    """
    fields: dict[str, object] = {}

    refdes = _REFDES_RE.match(text)
    if refdes:
        fields["refdes"] = refdes.group(1)

    voltage = _VOLTAGE_RE.search(text)
    if voltage:
        fields["voltage_rating_v"] = float(voltage.group(1))

    package = _PACKAGE_RE.search(text)
    if package:
        fields["package"] = package.group(1)

    tolerance = _TOLERANCE_RE.search(text)
    if tolerance:
        fields["tolerance_pct"] = float(tolerance.group(1))

    for token in re.findall(r"[一-鿿]{2,4}|\b[a-zA-Z]+\b", text):
        criticality = _normalise_criticality(token)
        if criticality is not None:
            fields["criticality"] = criticality
            break

    part = _PART_RE.search(text)
    if part and part.group(1) != fields.get("refdes"):
        fields["part_number"] = part.group(1)

    return fields


def _hit(rule_id: str, severity: Literal["hard", "warn"], message: str) -> RuleHit:
    return RuleHit(rule_id=rule_id, severity=severity, message=message)


def evaluate_bom_changes(changes: list[BomChangeItem]) -> list[RuleHit]:
    """Judge BOM substitutions against criticality and electrical tolerance."""
    hits: list[RuleHit] = []

    for change in changes:
        if change.criticality == "safety":
            hits.append(
                _hit(
                    "bom.safety_part_changed",
                    "hard",
                    f"{change.refdes} is a safety-critical part and its part "
                    f"number changed from {change.old_part_number} to "
                    f"{change.new_part_number}",
                )
            )
            continue

        if (
            change.old_voltage_rating_v is not None
            and change.new_voltage_rating_v is not None
            and change.new_voltage_rating_v < change.old_voltage_rating_v
        ):
            hits.append(
                _hit(
                    "bom.voltage_rating_downgraded",
                    "hard",
                    f"{change.refdes} replacement {change.new_part_number} is "
                    f"rated {change.new_voltage_rating_v} V, below the original "
                    f"{change.old_voltage_rating_v} V",
                )
            )
            continue

        if (
            change.old_tolerance_pct is not None
            and change.new_tolerance_pct is not None
            and change.new_tolerance_pct > change.old_tolerance_pct
        ):
            hits.append(
                _hit(
                    "bom.tolerance_loosened",
                    "hard",
                    f"{change.refdes} replacement tolerance widened from "
                    f"±{change.old_tolerance_pct}% to ±{change.new_tolerance_pct}%",
                )
            )
            continue

        if (
            change.criticality == "key"
            and change.new_part_number not in change.alternates
        ):
            hits.append(
                _hit(
                    "bom.key_part_outside_alternates",
                    "warn",
                    f"{change.refdes} is a key part and {change.new_part_number} "
                    f"is not in the approved alternates list",
                )
            )

    return hits
