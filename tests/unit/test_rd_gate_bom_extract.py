"""Tests for regex-first dirty BOM extraction and fast-model fallback."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any

import pytest

from services.rd_gate.domain.assess import collect_payload_changes
from services.rd_gate.domain.bom_rules import evaluate_bom_changes
from services.rd_gate.llm.router import (
    HttpRequest,
    ModelRouter,
    RouterSettings,
    TransportHttpError,
)
from services.rd_gate.retrieval.embedding import HashEmbedder
from services.rd_gate.workflows.bom_extract import (
    BomNoteExtraction,
    _ground_and_normalise,
    extract_bom_notes,
)
from services.rd_gate.workflows.executor import JobExecutor
from services.rd_gate.workflows.state_machine import JobState


def _settings(**overrides: object) -> RouterSettings:
    base: dict[str, object] = {
        "mode": "offline_deterministic",
        "base_url": "http://gateway.example.invalid/v1",
        "api_key": "test-key",
        "model_fast": "fast-test",
        "model_strong": "strong-test",
        "timeout_seconds": 15,
        "max_retries": 1,
    }
    base.update(overrides)
    return RouterSettings(**base)  # type: ignore[arg-type]


def _openai_envelope(content: str) -> str:
    return json.dumps(
        {
            "id": "chatcmpl-bom",
            "choices": [
                {"index": 0, "message": {"role": "assistant", "content": content}}
            ],
        }
    )


def test_regex_fast_path_skips_llm_even_in_openai_mode() -> None:
    calls: list[HttpRequest] = []

    def fail_if_called(req: HttpRequest) -> str:
        calls.append(req)
        raise AssertionError("regex-resolvable note must not invoke LLM")

    router = ModelRouter(_settings(mode="openai_compatible"), transport=fail_if_called)
    outcome = extract_bom_notes(
        ["Q1 原 IPB017N06N3G 换成 IPB017N03N3G，60V→30V"],
        router=router,
    )

    assert calls == []
    assert outcome.degraded is False
    assert outcome.unresolved_indices == []
    assert len(outcome.changes) == 1
    assert outcome.changes[0].old_voltage_rating_v == 60.0
    assert outcome.changes[0].new_voltage_rating_v == 30.0
    assert [ev.model_dump() for ev in outcome.events] == [
        {
            "stage": "bom_extract",
            "note_index": 0,
            "extractor": "regex",
            "resolved": True,
            "degraded": False,
            "action": "change",
        }
    ]


def test_offline_mode_leaves_unparseable_note_unresolved_without_network() -> None:
    def forbidden_transport(req: HttpRequest) -> str:
        raise AssertionError("offline mode must never make HTTP calls")

    router = ModelRouter(
        _settings(mode="offline_deterministic"), transport=forbidden_transport
    )
    outcome = extract_bom_notes(
        [
            "Q1 原 IPB017N06N3G 换成 IPB017N03N3G，60V→30V",
            "由于缺货，Q2 试产改贴了 IPB017N03N3G 顶替原 IPB017N06N3G",
        ],
        router=router,
    )

    assert outcome.degraded is False
    assert outcome.unresolved_indices == [1]
    assert len(outcome.changes) == 1
    assert [ev.model_dump() for ev in outcome.events] == [
        {
            "stage": "bom_extract",
            "note_index": 0,
            "extractor": "regex",
            "resolved": True,
            "degraded": False,
            "action": "change",
        },
        {
            "stage": "bom_extract",
            "note_index": 1,
            "extractor": "regex",
            "resolved": False,
            "degraded": False,
            "action": "unparseable",
        },
    ]


def test_openai_mode_routes_only_unresolved_notes_to_fast_model() -> None:
    requests: list[HttpRequest] = []

    def fake_transport(req: HttpRequest) -> str:
        requests.append(req)
        return _openai_envelope(
            json.dumps(
                {
                    "refdes": "Q2",
                    "old_part_number": "IPB017N06N3G",
                    "new_part_number": "IPB017N03N3G",
                    "criticality": "key",
                    "alternates": [],
                    "old_voltage_rating_v": 60.0,
                    "new_voltage_rating_v": 30.0,
                    "old_tolerance_pct": None,
                    "new_tolerance_pct": None,
                }
            )
        )

    router = ModelRouter(_settings(mode="openai_compatible"), transport=fake_transport)
    outcome = extract_bom_notes(
        [
            "F1 安规件 FUSE-250V-5A 替换为 FUSE-250V-3A",
            "库存 A0B1C2，关键件 Q2 用 30V 新料 IPB017N03N3G 替换 60V 旧料 IPB017N06N3G",
        ],
        router=router,
    )

    assert len(requests) == 1
    assert requests[0].body["model"] == "fast-test"
    assert outcome.degraded is False
    assert outcome.unresolved_indices == []
    assert len(outcome.changes) == 2
    assert outcome.changes[0].refdes == "F1"
    assert outcome.changes[1].refdes == "Q2"
    assert outcome.changes[1].criticality == "key"
    assert [ev.extractor for ev in outcome.events] == ["regex", "llm"]
    assert all(ev.resolved and not ev.degraded for ev in outcome.events)


def test_field_06_prompt_requests_minimal_object_for_complete_pair() -> None:
    requests: list[HttpRequest] = []

    def fake_transport(req: HttpRequest) -> str:
        requests.append(req)
        return _openai_envelope(
            json.dumps(
                {
                    "refdes": "Q1",
                    "old_part_number": "A1B2C3",
                    "new_part_number": "D4E5F6",
                    "criticality": "standard",
                    "old_voltage_rating_v": 60.0,
                    "new_voltage_rating_v": 30.0,
                }
            )
        )

    router = ModelRouter(_settings(mode="openai_compatible"), transport=fake_transport)
    outcome = extract_bom_notes(
        ["库存 A0B1C2，Q1 用 30V 新料 D4E5F6 替换 60V 旧料 A1B2C3"],
        router=router,
    )

    assert len(requests) == 1
    system_prompt = requests[0].body["messages"][0]["content"]
    assert "unrelated inventory" in system_prompt
    assert "minimal parsable object" in system_prompt
    assert "Use JSON null" in system_prompt
    assert "Return {} only when" in system_prompt
    assert outcome.degraded is False
    assert len(outcome.changes) == 1
    assert outcome.changes[0].refdes == "Q1"


def test_minimal_object_with_omitted_optional_fields_is_accepted() -> None:
    requests: list[HttpRequest] = []

    def fake_transport(req: HttpRequest) -> str:
        requests.append(req)
        return _openai_envelope(
            json.dumps(
                {
                    "refdes": "Q1",
                    "old_part_number": "A1B2C3",
                    "new_part_number": "D4E5F6",
                    "criticality": "standard",
                }
            )
        )

    router = ModelRouter(_settings(mode="openai_compatible"), transport=fake_transport)
    outcome = extract_bom_notes(
        ["库存 A0B1C2，Q1 用新料 D4E5F6 替换旧料 A1B2C3"],
        router=router,
    )

    assert len(requests) == 1
    assert outcome.degraded is False
    assert len(outcome.changes) == 1
    change = outcome.changes[0]
    assert change.old_voltage_rating_v is None
    assert change.new_voltage_rating_v is None
    assert change.old_tolerance_pct is None
    assert change.new_tolerance_pct is None


@pytest.mark.parametrize(
    "bad_body",
    [
        "not json",
        '{"refdes": "Q2"}',
        json.dumps(
            {
                "refdes": "Q2",
                "old_part_number": "IPB017N06N3G",
                "new_part_number": "IPB017N03N3G",
                "unexpected_field": 1,
            }
        ),
        json.dumps(
            {
                "refdes": "Q2",
                "old_part_number": "FAKE-OLD-1",
                "new_part_number": "FAKE-NEW-2",
            }
        ),
        "{}",
    ],
)
def test_llm_bom_extract_retries_and_degrades_on_invalid_or_fabricated_output(
    bad_body: str,
) -> None:
    calls = {"count": 0}

    def fake_transport(req: HttpRequest) -> str:
        calls["count"] += 1
        return _openai_envelope(bad_body)

    router = ModelRouter(
        _settings(mode="openai_compatible", max_retries=1),
        transport=fake_transport,
    )
    outcome = extract_bom_notes(
        ["关键件 Q2 原设计 IPB017N06N3G，实际试产用了 IPB017N03N3G 顶料"],
        router=router,
    )

    assert calls["count"] == 2
    assert outcome.degraded is True
    assert outcome.unresolved_indices == [0]
    assert outcome.changes == []
    assert [ev.model_dump() for ev in outcome.events] == [
        {
            "stage": "bom_extract",
            "note_index": 0,
            "extractor": "llm",
            "resolved": False,
            "degraded": True,
            "action": "unparseable",
        }
    ]


def test_bom_extraction_schema_forbids_extra_fields() -> None:
    with pytest.raises(ValueError):
        BomNoteExtraction.model_validate(
            {
                "refdes": "Q1",
                "old_part_number": "P1",
                "new_part_number": "P2",
                "extra": "nope",
            }
        )


class _FakeCursor:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    async def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows


class _EmptyConn:
    async def execute(self, query: str, params: tuple[Any, ...] = ()) -> _FakeCursor:
        return _FakeCursor([])


class _FakeJobRepository:
    def __init__(self) -> None:
        self.states: list[JobState] = []
        self.events: list[dict[str, Any]] = []
        self.completed: dict[str, Any] | None = None
        self.failed_reason: str | None = None

    async def update_state(self, conn: Any, *, job_id: str, state: JobState) -> None:
        self.states.append(state)

    async def append_event(
        self,
        conn: Any,
        *,
        job_id: str,
        step_name: str,
        event_type: str,
        payload: dict[str, Any],
    ) -> int:
        self.events.append(
            {"step_name": step_name, "event_type": event_type, "payload": payload}
        )
        return len(self.events)

    async def complete_job(
        self,
        conn: Any,
        *,
        job_id: str,
        gate_decision: str,
        result_payload: dict[str, Any],
    ) -> None:
        self.completed = {
            "gate_decision": gate_decision,
            "result_payload": result_payload,
        }

    async def fail_job(self, conn: Any, *, job_id: str, reason: str) -> None:
        self.failed_reason = reason


def test_executor_merges_duplicate_bom_diff_and_note_once() -> None:
    nominal = {
        "pwm_freq_khz": 100.0,
        "dead_time_ns": 150.0,
        "adc_vout_offset_mv": 3.2,
        "output_ripple_mvpp": 62.0,
        "full_load_efficiency_pct": 93.2,
        "load_regulation_pct": 0.35,
        "transient_overshoot_pct": 2.4,
        "ocp_trip_pct": 120.0,
        "mosfet_temp_rise_c": 37.5,
        "hipot_leakage_ma": 0.28,
    }
    repo = _FakeJobRepository()
    executor = JobExecutor(
        repo,  # type: ignore[arg-type]
        embedder=HashEmbedder(),
        router=ModelRouter(_settings()),
    )

    asyncio.run(
        executor.run_job(
            _EmptyConn(),  # type: ignore[arg-type]
            job_id="job-bom-dedupe",
            job_type="smps_dvt_release",
            target_component="LM5146",
            rev_version="Rev A",
            input_payload={
                "measurements": nominal,
                "bom_diff": [
                    {
                        "refdes": "Q3",
                        "criticality": "standard",
                        "old_part_number": "ACME-BUCK-3A",
                        "new_part_number": "BETA-BUCK-3A",
                    }
                ],
                "bom_notes": ["Q3 ACME-BUCK-3A 替换为 BETA-BUCK-3A"],
            },
        )
    )

    assert repo.completed is not None
    assert repo.completed["gate_decision"] == "FALLBACK"
    pin_hits = [
        event
        for event in repo.events
        if event["step_name"] == "FAST_RULE_CHECK"
        and event["payload"].get("rule_id") == "pin_to_pin.package_incompatible"
    ]
    assert len(pin_hits) == 1


def test_executor_deduplicates_repeated_safety_bom_hits() -> None:
    nominal = {
        "pwm_freq_khz": 100.0,
        "dead_time_ns": 150.0,
        "adc_vout_offset_mv": 3.2,
        "output_ripple_mvpp": 62.0,
        "full_load_efficiency_pct": 93.2,
        "load_regulation_pct": 0.35,
        "transient_overshoot_pct": 2.4,
        "ocp_trip_pct": 120.0,
        "mosfet_temp_rise_c": 37.5,
        "hipot_leakage_ma": 0.28,
    }
    repo = _FakeJobRepository()
    executor = JobExecutor(
        repo,  # type: ignore[arg-type]
        embedder=HashEmbedder(),
        router=ModelRouter(_settings()),
    )

    asyncio.run(
        executor.run_job(
            _EmptyConn(),  # type: ignore[arg-type]
            job_id="job-bom-safety-dedupe",
            job_type="smps_dvt_release",
            target_component="LM5146",
            rev_version="Rev A",
            input_payload={
                "measurements": nominal,
                "bom_diff": [
                    {
                        "refdes": "F9",
                        "criticality": "safety",
                        "old_part_number": "FUSE-250V-5A",
                        "new_part_number": "FUSE-250V-3A",
                    }
                ],
                "bom_notes": ["F9 安规件 FUSE-250V-5A 替换为 FUSE-250V-3A"],
            },
        )
    )

    assert repo.completed is not None
    assert repo.completed["gate_decision"] == "FALLBACK"
    bom_hits = [
        event
        for event in repo.events
        if event["step_name"] == "FAST_RULE_CHECK"
        and event["payload"].get("rule_id") == "bom.safety_part_changed"
    ]
    pin_hits = [
        event
        for event in repo.events
        if event["step_name"] == "FAST_RULE_CHECK"
        and event["payload"].get("rule_id") == "pin_to_pin.unknown_safety_part"
    ]
    assert len(bom_hits) == 1
    assert len(pin_hits) == 1


def test_executor_merges_note_voltage_into_sparse_bom_diff() -> None:
    nominal = {
        "pwm_freq_khz": 100.0,
        "dead_time_ns": 150.0,
        "adc_vout_offset_mv": 3.2,
        "output_ripple_mvpp": 62.0,
        "full_load_efficiency_pct": 93.2,
        "load_regulation_pct": 0.35,
        "transient_overshoot_pct": 2.4,
        "ocp_trip_pct": 120.0,
        "mosfet_temp_rise_c": 37.5,
        "hipot_leakage_ma": 0.28,
    }
    repo = _FakeJobRepository()
    executor = JobExecutor(
        repo,  # type: ignore[arg-type]
        embedder=HashEmbedder(),
        router=ModelRouter(_settings()),
    )

    asyncio.run(
        executor.run_job(
            _EmptyConn(),  # type: ignore[arg-type]
            job_id="job-bom-voltage-merge",
            job_type="smps_dvt_release",
            target_component="LM5146",
            rev_version="Rev A",
            input_payload={
                "measurements": nominal,
                "bom_diff": [
                    {
                        "refdes": "Q1",
                        "criticality": "standard",
                        "old_part_number": "IPB017N06N3G",
                        "new_part_number": "IPB017N03N3G",
                    }
                ],
                "bom_notes": ["Q1 原 IPB017N06N3G 换成 IPB017N03N3G，60V→30V"],
            },
        )
    )

    assert repo.completed is not None
    assert repo.completed["gate_decision"] == "FALLBACK"
    voltage_hits = [
        event
        for event in repo.events
        if event["step_name"] == "FAST_RULE_CHECK"
        and event["payload"].get("rule_id") == "bom.voltage_rating_downgraded"
    ]
    assert len(voltage_hits) == 1


def test_note_extracted_alternates_and_voltages_fill_sparse_bom_diff() -> None:
    note = "关键件 Q2 备选 A0B1C2，用 IPB017N03N3G 替换 IPB017N06N3G（60V 降为 30V）"
    extracted = _ground_and_normalise(
        note,
        BomNoteExtraction(
            refdes="Q2",
            old_part_number="IPB017N06N3G",
            new_part_number="IPB017N03N3G",
            criticality="key",
            alternates=["A0B1C2"],
            old_voltage_rating_v=60.0,
            new_voltage_rating_v=30.0,
        ),
    )
    sparse = {
        "refdes": "Q2",
        "criticality": "standard",
        "old_part_number": "IPB017N06N3G",
        "new_part_number": "IPB017N03N3G",
        "alternates": [],
    }

    merged = collect_payload_changes({"bom_diff": [sparse, extracted.model_dump()]})

    assert len(merged.changes) == 1
    change = merged.changes[0]
    assert change.criticality == "key"
    assert change.alternates == ["A0B1C2"]
    assert change.old_voltage_rating_v == 60.0
    assert change.new_voltage_rating_v == 30.0


def test_executor_bom_extract_failure_skips_synthesis_and_falls_back() -> None:
    nominal = {
        "pwm_freq_khz": 100.0,
        "dead_time_ns": 150.0,
        "adc_vout_offset_mv": 3.2,
        "output_ripple_mvpp": 62.0,
        "full_load_efficiency_pct": 93.2,
        "load_regulation_pct": 0.35,
        "transient_overshoot_pct": 2.4,
        "ocp_trip_pct": 120.0,
        "mosfet_temp_rise_c": 37.5,
        "hipot_leakage_ma": 0.28,
    }

    def failing_transport(req: HttpRequest) -> str:
        raise TransportHttpError(500, "gateway down")

    repo = _FakeJobRepository()
    router = ModelRouter(
        _settings(mode="openai_compatible", max_retries=1),
        transport=failing_transport,
    )
    executor = JobExecutor(repo, embedder=HashEmbedder(), router=router)  # type: ignore[arg-type]

    asyncio.run(
        executor.run_job(
            _EmptyConn(),  # type: ignore[arg-type]
            job_id="job-bom-fail",
            job_type="smps_dvt_release",
            target_component="LM5146",
            rev_version="Rev A",
            input_payload={
                "measurements": nominal,
                "spec_rev": "Rev A",
                "release_action": True,
                "bom_notes": ["关键件 Q2 本批试产用新器件顶料，型号待核实"],
            },
        )
    )

    assert repo.failed_reason is None
    assert repo.completed is not None
    assert repo.completed["gate_decision"] == "FALLBACK"
    assert repo.completed["result_payload"]["mode"] == "live_llm"
    assert JobState.SYNTHESIZE not in repo.states
    assert JobState.DOC_RETRIEVE not in repo.states
    bom_events = [
        ev
        for ev in repo.events
        if ev["step_name"] == "PARSE_INPUT"
        and ev["event_type"] == "tool_called"
        and ev["payload"].get("stage") == "bom_extract"
    ]
    assert bom_events == [
        {
            "step_name": "PARSE_INPUT",
            "event_type": "tool_called",
            "payload": {
                "stage": "bom_extract",
                "note_index": 0,
                "extractor": "llm",
                "resolved": False,
                "degraded": True,
                "action": "unparseable",
            },
        }
    ]


@pytest.mark.parametrize(
    ("note", "model_json"),
    [
        # 1) Downgrade safety/key criticality to standard -> must degrade
        (
            "关键件 Q2 原设计 IPB017N06N3G，实际试产用了 IPB017N03N3G 顶料",
            json.dumps(
                {
                    "refdes": "Q2",
                    "old_part_number": "IPB017N06N3G",
                    "new_part_number": "IPB017N03N3G",
                    "criticality": "standard",
                }
            ),
        ),
        # 2) Fabricate safety criticality when note declared none -> must degrade
        (
            "Q2 试产用了 IPB017N03N3G 顶替原 IPB017N06N3G",
            json.dumps(
                {
                    "refdes": "Q2",
                    "old_part_number": "IPB017N06N3G",
                    "new_part_number": "IPB017N03N3G",
                    "criticality": "safety",
                }
            ),
        ),
        # 3) Stuff new_part_number into alternates to bypass key-part check -> degrade
        (
            "关键件 Q2 原设计 IPB017N06N3G，实际试产用了 IPB017N03N3G 顶料",
            json.dumps(
                {
                    "refdes": "Q2",
                    "old_part_number": "IPB017N06N3G",
                    "new_part_number": "IPB017N03N3G",
                    "criticality": "key",
                    "alternates": ["IPB017N03N3G"],
                }
            ),
        ),
        # 4) Fabricate voltage ratings when note has none -> must degrade
        (
            "Q2 试产用了 IPB017N03N3G 顶替原 IPB017N06N3G",
            json.dumps(
                {
                    "refdes": "Q2",
                    "old_part_number": "IPB017N06N3G",
                    "new_part_number": "IPB017N03N3G",
                    "old_voltage_rating_v": 60.0,
                    "new_voltage_rating_v": 30.0,
                }
            ),
        ),
        # 5) Single unpaired voltage in note -> must degrade
        (
            "Q2 试产用了 IPB017N03N3G 顶替原 IPB017N06N3G，60V",
            json.dumps(
                {
                    "refdes": "Q2",
                    "old_part_number": "IPB017N06N3G",
                    "new_part_number": "IPB017N03N3G",
                }
            ),
        ),
        # 6) Truncated part number (substring only, not exact token) -> must degrade
        (
            "Q2 试产用了 IPB017N03N3G 顶替原 IPB017N06N3G",
            json.dumps(
                {
                    "refdes": "Q2",
                    "old_part_number": "PB017N06N3G",
                    "new_part_number": "IPB017N03N3G",
                }
            ),
        ),
        # 7) NaN float value -> must degrade
        (
            "Q2 试产用了 IPB017N03N3G 顶替原 IPB017N06N3G（60V 降为 30V）",
            (
                '{"refdes": "Q2", "old_part_number": "IPB017N06N3G", '
                '"new_part_number": "IPB017N03N3G", "old_voltage_rating_v": NaN}'
            ),
        ),
    ],
)
def test_bom_llm_grounding_rejects_bypass_and_fabrication(
    note: str, model_json: str
) -> None:
    router = ModelRouter(
        _settings(mode="openai_compatible", max_retries=0),
        transport=lambda _req: _openai_envelope(model_json),
    )

    outcome = extract_bom_notes([note], router=router)

    assert outcome.degraded is True
    assert outcome.unresolved_indices == [0]
    assert outcome.changes == []


def test_bom_llm_omitted_voltage_uses_authoritative_deterministic_pair() -> None:
    note = "库存 A0B1C2，关键件 Q2 用 30V 新料 D4E5F6 替换 60V 旧料 A1B2C3"
    payload = json.dumps(
        {
            "refdes": "Q2",
            "old_part_number": "A1B2C3",
            "new_part_number": "D4E5F6",
            "criticality": "key",
            "old_voltage_rating_v": None,
            "new_voltage_rating_v": None,
        }
    )
    router = ModelRouter(
        _settings(mode="openai_compatible", max_retries=0),
        transport=lambda _req: _openai_envelope(payload),
    )

    outcome = extract_bom_notes([note], router=router)

    assert outcome.degraded is False
    assert len(outcome.changes) == 1
    assert outcome.changes[0].old_voltage_rating_v == 60.0
    assert outcome.changes[0].new_voltage_rating_v == 30.0


def test_blank_and_non_string_notes_mark_invalid_not_llm() -> None:
    def forbidden_transport(req: HttpRequest) -> str:
        raise AssertionError("invalid notes must not invoke LLM")

    repo = _FakeJobRepository()
    router = ModelRouter(
        _settings(mode="openai_compatible"), transport=forbidden_transport
    )
    executor = JobExecutor(repo, embedder=HashEmbedder(), router=router)  # type: ignore[arg-type]
    nominal = {
        "pwm_freq_khz": 100.0,
        "dead_time_ns": 150.0,
        "adc_vout_offset_mv": 3.2,
        "output_ripple_mvpp": 62.0,
        "full_load_efficiency_pct": 93.2,
        "load_regulation_pct": 0.35,
        "transient_overshoot_pct": 2.4,
        "ocp_trip_pct": 120.0,
        "mosfet_temp_rise_c": 37.5,
        "hipot_leakage_ma": 0.28,
    }

    asyncio.run(
        executor.run_job(
            _EmptyConn(),  # type: ignore[arg-type]
            job_id="job-invalid-notes",
            job_type="smps_dvt_release",
            target_component="LM5146",
            rev_version="Rev A",
            input_payload={
                "measurements": nominal,
                "spec_rev": "Rev A",
                "release_action": True,
                "bom_notes": ["   ", 123],
            },
        )
    )

    assert repo.completed is not None
    assert repo.completed["gate_decision"] == "FALLBACK"
    assert repo.completed["result_payload"]["mode"] == "offline_deterministic"
    bom_events = [
        ev["payload"]
        for ev in repo.events
        if ev["step_name"] == "PARSE_INPUT"
        and ev["event_type"] == "tool_called"
        and ev["payload"].get("stage") == "bom_extract"
    ]
    assert bom_events == [
        {
            "stage": "bom_extract",
            "note_index": 0,
            "extractor": "invalid",
            "resolved": False,
            "degraded": True,
            "action": "invalid",
        },
        {
            "stage": "bom_extract",
            "note_index": 1,
            "extractor": "invalid",
            "resolved": False,
            "degraded": True,
            "action": "invalid",
        },
    ]


def test_executor_runs_live_bom_extract_off_event_loop_and_persists_events() -> None:
    nominal = {
        "pwm_freq_khz": 100.0,
        "dead_time_ns": 150.0,
        "adc_vout_offset_mv": 3.2,
        "output_ripple_mvpp": 62.0,
        "full_load_efficiency_pct": 93.2,
        "load_regulation_pct": 0.35,
        "transient_overshoot_pct": 2.4,
        "ocp_trip_pct": 120.0,
        "mosfet_temp_rise_c": 37.5,
        "hipot_leakage_ma": 0.28,
    }
    observed_threads: list[int] = []
    main_thread_id = threading.get_ident()

    def slow_transport(req: HttpRequest) -> str:
        observed_threads.append(threading.get_ident())
        time.sleep(0.05)
        return _openai_envelope(
            json.dumps(
                {
                    "refdes": "Q2",
                    "old_part_number": "A1B2C3",
                    "new_part_number": "D4E5F6",
                    "criticality": "standard",
                    "old_voltage_rating_v": 60.0,
                    "new_voltage_rating_v": 30.0,
                }
            )
        )

    repo = _FakeJobRepository()
    router = ModelRouter(_settings(mode="openai_compatible"), transport=slow_transport)
    executor = JobExecutor(repo, embedder=HashEmbedder(), router=router)  # type: ignore[arg-type]

    async def run_with_concurrent_ticker() -> int:
        ticks = 0

        async def ticker() -> None:
            nonlocal ticks
            for _ in range(5):
                await asyncio.sleep(0.01)
                ticks += 1

        ticker_task = asyncio.create_task(ticker())
        await executor.run_job(
            _EmptyConn(),  # type: ignore[arg-type]
            job_id="job-bom-thread",
            job_type="smps_dvt_release",
            target_component="LM5146",
            rev_version="Rev A",
            input_payload={
                "measurements": nominal,
                "spec_rev": "Rev A",
                "release_action": True,
                "bom_notes": [
                    "库存 A0B1C2，Q2 用 30V 新料 D4E5F6 替换 60V 旧料 A1B2C3"
                ],
            },
        )
        await ticker_task
        return ticks

    ticks = asyncio.run(run_with_concurrent_ticker())

    assert ticks >= 2, "event loop must stay responsive while BOM HTTP call runs"
    assert observed_threads and observed_threads[0] != main_thread_id
    assert repo.completed is not None
    assert repo.completed["gate_decision"] == "FALLBACK"
    assert repo.completed["result_payload"]["mode"] == "live_llm"
    assert any(
        ev["step_name"] == "PARSE_INPUT"
        and ev["payload"].get("extractor") == "llm"
        and ev["payload"].get("resolved") is True
        for ev in repo.events
    )


@pytest.mark.parametrize(
    "note",
    [
        "Q1 原 IPB017N06N3G 无需替换 IPB017N03N3G",
        "Q1 原 IPB017N06N3G 不换成 IPB017N03N3G",
        "Q1 原 IPB017N06N3G 不会替换 IPB017N03N3G",
        "Q1 原 IPB017N06N3G 不再替换 IPB017N03N3G",
        "Q1 原 IPB017N06N3G 未曾替换 IPB017N03N3G",
        "Q1 原 IPB017N06N3G 不需要替换 IPB017N03N3G",
        "Q1 原 IPB017N06N3G 没换成 IPB017N03N3G",
        "Q1 原 IPB017N06N3G 无替换 IPB017N03N3G",
        "Q1 原 IPB017N06N3G 不必替换 IPB017N03N3G",
        "Q1 原 IPB017N06N3G 勿替换为 IPB017N03N3G",
        "Q1 原 IPB017N06N3G 别换成 IPB017N03N3G",
        "Q1 仍用原料 IPB017N06N3G",
    ],
)
def test_live_mode_no_change_never_calls_llm_and_never_degrades(note: str) -> None:
    def fail_if_called(req: HttpRequest) -> str:
        raise AssertionError(f"no_change note must not invoke LLM: {note}")

    router = ModelRouter(_settings(mode="openai_compatible"), transport=fail_if_called)
    outcome = extract_bom_notes([note], router=router)

    assert outcome.degraded is False
    assert outcome.changes == []
    assert outcome.unresolved_indices == []
    assert [ev.model_dump() for ev in outcome.events] == [
        {
            "stage": "bom_extract",
            "note_index": 0,
            "extractor": "regex",
            "resolved": True,
            "degraded": False,
            "action": "no_change",
        }
    ]


@pytest.mark.parametrize(
    "note",
    [
        "Q1 待确认是否将 IPB017N06N3G 替换为 IPB017N03N3G",
        "Q1 变更待定，原 IPB017N06N3G 替换 IPB017N03N3G",
        "Q1 替代方案待评估：IPB017N06N3G -> IPB017N03N3G",
        "Q1 原 IPB017N06N3G 尚未替换为 IPB017N03N3G",
        "Q1 原 IPB017N06N3G 待评审是否换成 IPB017N03N3G",
        "可能将 Q1 原 IPB017N06N3G 换成 IPB017N03N3G",
        "如果 Q1 原 IPB017N06N3G 换成 IPB017N03N3G",
        "若 Q1 原 IPB017N06N3G 改为 IPB017N03N3G",
    ],
)
def test_live_mode_uncertain_never_calls_llm_and_always_degrades(note: str) -> None:
    def fail_if_called(req: HttpRequest) -> str:
        raise AssertionError(f"uncertain note must not invoke LLM: {note}")

    router = ModelRouter(_settings(mode="openai_compatible"), transport=fail_if_called)
    outcome = extract_bom_notes([note], router=router)

    assert outcome.degraded is True
    assert outcome.changes == []
    assert outcome.unresolved_indices == [0]
    assert [ev.model_dump() for ev in outcome.events] == [
        {
            "stage": "bom_extract",
            "note_index": 0,
            "extractor": "regex",
            "resolved": False,
            "degraded": True,
            "action": "uncertain",
        }
    ]


@pytest.mark.parametrize(
    "note",
    [
        "Q1 原 IPB017N06N3G 不会替换 IPB017N03N3G",
        "Q1 变更待定，IPB017N06N3G 换成 IPB017N03N3G",
        "Q1 检查散热片装配位置",
    ],
)
def test_ground_and_normalise_rejects_non_affirmative_notes(note: str) -> None:
    extracted = BomNoteExtraction(
        refdes="Q1",
        old_part_number="IPB017N06N3G",
        new_part_number="IPB017N03N3G",
    )
    with pytest.raises(ValueError):
        _ground_and_normalise(note, extracted)


def test_live_executor_full_path_with_no_change_and_uncertain_notes() -> None:
    nominal = {
        "pwm_freq_khz": 100.0,
        "dead_time_ns": 150.0,
        "adc_vout_offset_mv": 3.2,
        "output_ripple_mvpp": 62.0,
        "full_load_efficiency_pct": 93.2,
        "load_regulation_pct": 0.35,
        "transient_overshoot_pct": 2.4,
        "ocp_trip_pct": 120.0,
        "mosfet_temp_rise_c": 37.5,
        "hipot_leakage_ma": 0.28,
    }
    embedder = HashEmbedder()
    vec_a = "[" + ",".join(str(x) for x in embedder.embed_one("dead-time ripple")) + "]"
    vec_b = (
        "[" + ",".join(str(x) for x in embedder.embed_one("input voltage VIN")) + "]"
    )

    class _Lm5146Conn:
        async def execute(
            self, query: str, params: tuple[Any, ...] = ()
        ) -> _FakeCursor:
            if "SELECT DISTINCT rev_version" in query:
                return _FakeCursor([("Rev A",)])
            return _FakeCursor(
                [
                    (
                        "lm5146-datasheet-rev-a",
                        "LM5146",
                        "datasheet",
                        "Rev A",
                        "active",
                        "c1",
                        "lm5146-datasheet-rev-a",
                        "LM5146",
                        "Rev A",
                        "datasheet",
                        1,
                        "1 Features",
                        "14-ns adaptive dead-time control and low ripple",
                        vec_a,
                    ),
                    (
                        "lm5146-datasheet-rev-a",
                        "LM5146",
                        "datasheet",
                        "Rev A",
                        "active",
                        "c2",
                        "lm5146-datasheet-rev-a",
                        "LM5146",
                        "Rev A",
                        "datasheet",
                        6,
                        "7.1 Absolute Maximum Ratings",
                        "Input voltage VIN: -0.3 V to 100 V.",
                        vec_b,
                    ),
                ]
            )

    def synthesis_only_transport(req: HttpRequest) -> str:
        assert req.body["model"] != "fast-test", (
            "no_change/uncertain must not call fast LLM"
        )
        return _openai_envelope(
            json.dumps(
                {
                    "findings": ["No BOM change; DVT metrics nominal."],
                    "citations": [
                        {
                            "doc_id": "lm5146-datasheet-rev-a",
                            "rev_version": "Rev A",
                            "page_num": 1,
                            "section_ref": "1 Features",
                            "excerpt": "14-ns adaptive dead-time control and low ripple",
                        }
                    ],
                }
            )
        )

    # 1) no_change note only -> must not degrade to FALLBACK
    repo_ok = _FakeJobRepository()
    router_ok = ModelRouter(
        _settings(mode="openai_compatible"), transport=synthesis_only_transport
    )
    executor_ok = JobExecutor(repo_ok, embedder=embedder, router=router_ok)  # type: ignore[arg-type]
    asyncio.run(
        executor_ok.run_job(
            _Lm5146Conn(),  # type: ignore[arg-type]
            job_id="job-no-change",
            job_type="smps_dvt_release",
            target_component="LM5146",
            rev_version="Rev A",
            input_payload={
                "measurements": nominal,
                "spec_rev": "Rev A",
                "release_action": True,
                "bom_notes": ["Q1 原 IPB017N06N3G 不会替换 IPB017N03N3G"],
            },
        )
    )
    assert repo_ok.failed_reason is None
    assert repo_ok.completed is not None
    assert repo_ok.completed["gate_decision"] == "NEEDS_REVIEW"
    assert JobState.DOC_RETRIEVE in repo_ok.states
    assert any(
        ev["step_name"] == "PARSE_INPUT" and ev["payload"].get("action") == "no_change"
        for ev in repo_ok.events
    )

    # 2) uncertain note -> must never call fast OR strong LLM, skips synthesis and FALLBACK
    def forbid_all_llm(req: HttpRequest) -> str:
        raise AssertionError("uncertain note must skip LLM completely")

    repo_uncertain = _FakeJobRepository()
    router_uncertain = ModelRouter(
        _settings(mode="openai_compatible"), transport=forbid_all_llm
    )
    executor_uncertain = JobExecutor(
        repo_uncertain,
        embedder=embedder,
        router=router_uncertain,  # type: ignore[arg-type]
    )
    asyncio.run(
        executor_uncertain.run_job(
            _Lm5146Conn(),  # type: ignore[arg-type]
            job_id="job-uncertain",
            job_type="smps_dvt_release",
            target_component="LM5146",
            rev_version="Rev A",
            input_payload={
                "measurements": nominal,
                "spec_rev": "Rev A",
                "release_action": True,
                "bom_notes": ["Q1 替代方案待评估：IPB017N06N3G -> IPB017N03N3G"],
            },
        )
    )
    assert repo_uncertain.failed_reason is None
    assert repo_uncertain.completed is not None
    assert repo_uncertain.completed["gate_decision"] == "FALLBACK"
    assert JobState.SYNTHESIZE not in repo_uncertain.states


def test_live_direction_cross_validation_rejects_swapped_and_ambiguous() -> None:
    note = "库存 A0B1C2，Q1 用 30V 新料 D4E5F6 替换 60V 旧料 A1B2C3"

    # Swapped direction from LLM -> must degrade
    swapped_payload = json.dumps(
        {
            "refdes": "Q1",
            "old_part_number": "D4E5F6",
            "new_part_number": "A1B2C3",
            "old_voltage_rating_v": 30.0,
            "new_voltage_rating_v": 60.0,
        }
    )
    router_swapped = ModelRouter(
        _settings(mode="openai_compatible", max_retries=0),
        transport=lambda _req: _openai_envelope(swapped_payload),
    )
    swapped_outcome = extract_bom_notes([note], router=router_swapped)
    assert swapped_outcome.degraded is True
    assert swapped_outcome.changes == []

    # Correct direction from LLM (even with omitted voltages) -> old=60V, new=30V
    correct_payload = json.dumps(
        {
            "refdes": "Q1",
            "old_part_number": "A1B2C3",
            "new_part_number": "D4E5F6",
            "old_voltage_rating_v": None,
            "new_voltage_rating_v": None,
        }
    )
    router_ok = ModelRouter(
        _settings(mode="openai_compatible", max_retries=0),
        transport=lambda _req: _openai_envelope(correct_payload),
    )
    ok_outcome = extract_bom_notes([note], router=router_ok)
    assert ok_outcome.degraded is False
    assert len(ok_outcome.changes) == 1
    assert ok_outcome.changes[0].old_part_number == "A1B2C3"
    assert ok_outcome.changes[0].new_part_number == "D4E5F6"
    assert ok_outcome.changes[0].old_voltage_rating_v == 60.0
    assert ok_outcome.changes[0].new_voltage_rating_v == 30.0

    # Ambiguous direction in live mode -> must degrade rather than accept guess
    ambiguous_note = "库存 A0B1C2，Q1 A1B2C3 替换 D4E5F6"
    ambiguous_outcome = extract_bom_notes([ambiguous_note], router=router_ok)
    assert ambiguous_outcome.degraded is True
    assert ambiguous_outcome.changes == []


@pytest.mark.parametrize(
    "context_word",
    ["替代料", "替代型号", "备用料", "可替代", "允许代用"],
)
def test_bom_llm_accepts_expanded_alternate_context_phrases(context_word: str) -> None:
    note = (
        f"关键件 Q2 {context_word} A0B1C2，"
        "用 IPB017N03N3G 替换 IPB017N06N3G（60V 降为 30V）"
    )
    payload = json.dumps(
        {
            "refdes": "Q2",
            "old_part_number": "IPB017N06N3G",
            "new_part_number": "IPB017N03N3G",
            "criticality": "key",
            "alternates": ["A0B1C2"],
            "old_voltage_rating_v": 60.0,
            "new_voltage_rating_v": 30.0,
        }
    )
    router = ModelRouter(
        _settings(mode="openai_compatible", max_retries=0),
        transport=lambda _req: _openai_envelope(payload),
    )

    outcome = extract_bom_notes([note], router=router)

    assert outcome.degraded is False
    assert len(outcome.changes) == 1
    assert outcome.changes[0].alternates == ["A0B1C2"]


def test_live_bom_extract_retains_change_when_trailing_clause_unchanged() -> None:
    note = "库存 A0B1C2，Q1 用 30V 新料 D4E5F6 替换 60V 旧料 A1B2C3，其余保持原样"
    payload = json.dumps(
        {
            "refdes": "Q1",
            "old_part_number": "A1B2C3",
            "new_part_number": "D4E5F6",
            "old_voltage_rating_v": 60.0,
            "new_voltage_rating_v": 30.0,
        }
    )
    router = ModelRouter(
        _settings(mode="openai_compatible", max_retries=0),
        transport=lambda _req: _openai_envelope(payload),
    )

    outcome = extract_bom_notes([note], router=router)

    assert outcome.degraded is False
    assert len(outcome.changes) == 1
    change = outcome.changes[0]
    assert change.refdes == "Q1"
    assert change.old_part_number == "A1B2C3"
    assert change.new_part_number == "D4E5F6"
    assert change.old_voltage_rating_v == 60.0
    assert change.new_voltage_rating_v == 30.0
    hits = evaluate_bom_changes(outcome.changes)
    assert any(
        h.rule_id == "bom.voltage_rating_downgraded" and h.severity == "hard"
        for h in hits
    )
