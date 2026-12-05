"""Tests for regex-first dirty BOM extraction and fast-model fallback."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any

import pytest

from services.rd_gate.llm.router import (
    HttpRequest,
    ModelRouter,
    RouterSettings,
    TransportHttpError,
)
from services.rd_gate.retrieval.embedding import HashEmbedder
from services.rd_gate.workflows.bom_extract import BomNoteExtraction, extract_bom_notes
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
        },
        {
            "stage": "bom_extract",
            "note_index": 1,
            "extractor": "regex",
            "resolved": False,
            "degraded": False,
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
            "关键件 Q2 试产实际贴装 IPB017N03N3G 顶料原方案 IPB017N06N3G（60V 降为 30V）",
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
    note = "关键件 Q2 用 30V 新料 D4E5F6 顶替 60V 旧料 A1B2C3"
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
        },
        {
            "stage": "bom_extract",
            "note_index": 1,
            "extractor": "invalid",
            "resolved": False,
            "degraded": True,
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
                "bom_notes": ["Q2 用 30V 新料 D4E5F6 顶替 60V 旧料 A1B2C3"],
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
