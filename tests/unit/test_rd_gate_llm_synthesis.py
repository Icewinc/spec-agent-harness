"""Tests for bounded read-only tool-calling synthesis and citation grounding."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any

import pytest

from services.rd_gate.domain.gate import Decision, GateInput, decide
from services.rd_gate.llm.router import (
    HttpRequest,
    ModelRouter,
    RouterSettings,
    TransportHttpError,
)
from services.rd_gate.retrieval.embedding import HashEmbedder
from services.rd_gate.retrieval.repository import (
    ChunkRecord,
    DocumentRecord,
    InMemoryChunkRepository,
)
from services.rd_gate.tools.readonly import ReadOnlyTools
from services.rd_gate.workflows.executor import JobExecutor
from services.rd_gate.workflows.synthesis import run_synthesis


def _settings(**overrides: object) -> RouterSettings:
    base: dict[str, object] = {
        "mode": "openai_compatible",
        "base_url": "http://gateway.example.invalid/v1",
        "api_key": "test-key",
        "model_fast": "fast-test",
        "model_strong": "strong-test",
        "timeout_seconds": 15,
        "max_retries": 1,
    }
    base.update(overrides)
    return RouterSettings(**base)  # type: ignore[arg-type]


def _make_tools() -> tuple[ReadOnlyTools, list[tuple[DocumentRecord, ChunkRecord]]]:
    embedder = HashEmbedder()
    active_doc = DocumentRecord(
        doc_id="esp32-soc-errata-v3.1",
        target_component="ESP32",
        doc_category="errata",
        rev_version="v3.1",
        effective_status="active",
    )
    superseded_doc = DocumentRecord(
        doc_id="esp32-soc-errata-v2.6",
        target_component="ESP32",
        doc_category="errata",
        rev_version="v2.6",
        effective_status="superseded",
    )
    chunks = [
        ChunkRecord(
            chunk_id="c1",
            doc_id="esp32-soc-errata-v3.1",
            target_component="ESP32",
            rev_version="v3.1",
            doc_category="errata",
            page_num=15,
            section_ref="3.7 [CPU-3.21] Description",
            content="CPU halts when reading five FIFO registers while interrupted.",
            embedding=embedder.embed_one(
                "CPU halts when reading five FIFO registers while interrupted."
            ),
        ),
        ChunkRecord(
            chunk_id="c2",
            doc_id="esp32-soc-errata-v3.1",
            target_component="ESP32",
            rev_version="v3.1",
            doc_category="errata",
            page_num=23,
            section_ref="3.19 [WDT-3.15] Description",
            content="Interrupt watchdog livelock on ESP32 v3.0.",
            embedding=embedder.embed_one("Interrupt watchdog livelock on ESP32 v3.0."),
        ),
        ChunkRecord(
            chunk_id="c-old",
            doc_id="esp32-soc-errata-v2.6",
            target_component="ESP32",
            rev_version="v2.6",
            doc_category="errata",
            page_num=32,
            section_ref="4 Revision History",
            content="Superseded v2.6 revision.",
            embedding=embedder.embed_one("Superseded v2.6 revision."),
        ),
    ]
    repo = InMemoryChunkRepository(
        documents=[active_doc, superseded_doc],
        chunks=chunks,
    )
    tools = ReadOnlyTools(repository=repo, job_history=[], embedder=embedder)
    return tools, [(active_doc, chunks[0]), (active_doc, chunks[1])]


def _tool_call_envelope(calls: list[tuple[str, str, dict[str, Any]]]) -> str:
    return json.dumps(
        {
            "id": "chatcmpl-tool",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": call_id,
                                "type": "function",
                                "function": {
                                    "name": name,
                                    "arguments": json.dumps(args),
                                },
                            }
                            for call_id, name, args in calls
                        ],
                    },
                }
            ],
        }
    )


def _final_envelope(payload: dict[str, Any]) -> str:
    return json.dumps(
        {
            "id": "chatcmpl-final",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(payload),
                    },
                }
            ],
        }
    )


def test_bounded_tool_calling_succeeds_within_three_steps() -> None:
    tools, _ = _make_tools()
    seen_requests: list[HttpRequest] = []
    responses = [
        _tool_call_envelope([("call_1", "get_active_doc_versions", {})]),
        _tool_call_envelope(
            [("call_2", "lookup_errata_by_code", {"code": "CPU-3.21"})]
        ),
        _tool_call_envelope(
            [
                (
                    "call_3",
                    "search_controlled_docs",
                    {"text": "FIFO registers", "limit": 2},
                )
            ]
        ),
        _final_envelope(
            {
                "findings": ["Matches CPU-3.21 FIFO access halt."],
                "citations": [
                    {
                        "doc_id": "esp32-soc-errata-v3.1",
                        "rev_version": "v3.1",
                        "page_num": 15,
                        "section_ref": "3.7 [CPU-3.21] Description",
                        "excerpt": "CPU halts when reading five FIFO registers while interrupted.",
                    }
                ],
                "mode": "offline_deterministic",
            }
        ),
    ]

    def fake_transport(req: HttpRequest) -> str:
        seen_requests.append(req)
        return responses[len(seen_requests) - 1]

    router = ModelRouter(_settings(), transport=fake_transport)
    outcome = run_synthesis(
        router=router,
        tools=tools,
        target_component="ESP32",
        rev_version="v3.1",
        question="Why did CPU halt?",
        evidence=[],
        rule_hits=[],
    )

    assert outcome.result.degraded is False
    assert outcome.result.mode == "live_llm"
    assert outcome.result.citations[0].page_num == 15
    assert len(outcome.tool_events) == 3
    assert [ev["step"] for ev in outcome.tool_events] == [1, 2, 3]
    assert all(ev["ok"] is True for ev in outcome.tool_events)

    # Exposed tool schemas must never allow target_component or rev_version.
    exposed_tools = seen_requests[0].body["tools"]
    assert [t["function"]["name"] for t in exposed_tools] == [
        "search_controlled_docs",
        "lookup_errata_by_code",
        "get_active_doc_versions",
    ]
    for tool_def in exposed_tools:
        props = tool_def["function"]["parameters"]["properties"]
        assert "target_component" not in props
        assert "rev_version" not in props


def test_fourth_tool_step_is_blocked_and_degrades() -> None:
    tools, _ = _make_tools()
    step = {"n": 0}
    responses = [
        _tool_call_envelope([("c1", "get_active_doc_versions", {})]),
        _tool_call_envelope([("c2", "lookup_errata_by_code", {"code": "CPU-3.21"})]),
        _tool_call_envelope([("c3", "search_controlled_docs", {"text": "FIFO"})]),
        _tool_call_envelope([("c4", "search_controlled_docs", {"text": "WDT"})]),
    ]

    def fake_transport(req: HttpRequest) -> str:
        idx = step["n"]
        step["n"] += 1
        return responses[idx]

    router = ModelRouter(_settings(), transport=fake_transport)
    outcome = run_synthesis(
        router=router,
        tools=tools,
        target_component="ESP32",
        rev_version="v3.1",
        question="q",
        evidence=[],
        rule_hits=[],
    )

    assert outcome.result.degraded is True
    assert outcome.result.mode == "live_llm"
    assert len(outcome.tool_events) == 4
    assert outcome.tool_events[-1]["step"] == 4
    assert outcome.tool_events[-1]["ok"] is False


@pytest.mark.parametrize(
    ("tool_name", "tool_args"),
    [
        ("get_job_history", {}),
        ("execute_sql", {"sql": "SELECT 1"}),
        ("search_controlled_docs", {"text": "FIFO", "rev_version": "v2.6"}),
        ("search_controlled_docs", {"text": "FIFO", "target_component": "STM32"}),
        ("lookup_errata_by_code", {"code": "CPU-3.21", "target_component": "ESP32"}),
        ("get_active_doc_versions", {"target_component": "ESP32"}),
        ("search_controlled_docs", {"text": "   "}),
    ],
)
def test_disallowed_tool_or_cross_version_arguments_degrade_immediately(
    tool_name: str,
    tool_args: dict[str, Any],
) -> None:
    tools, _ = _make_tools()
    calls = {"n": 0}

    def fake_transport(req: HttpRequest) -> str:
        calls["n"] += 1
        return _tool_call_envelope([("c1", tool_name, tool_args)])

    router = ModelRouter(_settings(), transport=fake_transport)
    outcome = run_synthesis(
        router=router,
        tools=tools,
        target_component="ESP32",
        rev_version="v3.1",
        question="q",
        evidence=[],
        rule_hits=[],
    )

    assert calls["n"] == 1
    assert outcome.result.degraded is True
    assert len(outcome.tool_events) == 1
    assert outcome.tool_events[0]["ok"] is False


def test_fabricated_citation_outside_tool_anchors_degrades_to_fallback() -> None:
    tools, _ = _make_tools()
    responses = [
        _tool_call_envelope([("c1", "lookup_errata_by_code", {"code": "CPU-3.21"})]),
        _final_envelope(
            {
                "findings": ["Fabricated page number."],
                "citations": [
                    {
                        "doc_id": "esp32-soc-errata-v3.1",
                        "rev_version": "v3.1",
                        "page_num": 999,
                        "section_ref": "3.7 [CPU-3.21] Description",
                        "excerpt": "Hallucinated excerpt",
                    }
                ],
            }
        ),
    ]
    idx = {"i": 0}

    def fake_transport(req: HttpRequest) -> str:
        res = responses[idx["i"]]
        idx["i"] += 1
        return res

    router = ModelRouter(_settings(), transport=fake_transport)
    outcome = run_synthesis(
        router=router,
        tools=tools,
        target_component="ESP32",
        rev_version="v3.1",
        question="q",
        evidence=[],
        rule_hits=[],
    )

    assert outcome.result.degraded is True
    assert outcome.result.citations == []
    decision = decide(
        GateInput(
            rule_hits=[],
            evidence_count=2,
            has_page_anchors=True,
            has_active_document=True,
            parse_incomplete=False,
            release_action=False,
            synthesis_degraded=outcome.result.degraded,
        )
    )
    assert decision.decision is Decision.FALLBACK


def test_tool_execution_exception_degrades_cleanly() -> None:
    tools, _ = _make_tools()

    def broken_search(**kwargs: Any) -> list[Any]:
        raise RuntimeError("boom")

    tools.search_controlled_docs = broken_search  # type: ignore[method-assign]

    def fake_transport(req: HttpRequest) -> str:
        return _tool_call_envelope([("c1", "search_controlled_docs", {"text": "FIFO"})])

    router = ModelRouter(_settings(), transport=fake_transport)
    outcome = run_synthesis(
        router=router,
        tools=tools,
        target_component="ESP32",
        rev_version="v3.1",
        question="q",
        evidence=[],
        rule_hits=[],
    )

    assert outcome.result.degraded is True
    assert outcome.tool_events == [
        {
            "tool": "search_controlled_docs",
            "arguments": {"text": "FIFO"},
            "ok": False,
            "result_count": 0,
            "step": 1,
        }
    ]


def test_offline_synthesis_exposes_no_tools_and_makes_no_http_calls() -> None:
    tools, pairs = _make_tools()
    evidence = tools.search_controlled_docs(
        target_component="ESP32",
        rev_version="v3.1",
        text="FIFO",
        limit=2,
    )

    def forbidden_transport(req: HttpRequest) -> str:
        raise AssertionError("offline mode must never invoke transport")

    router = ModelRouter(
        _settings(mode="offline_deterministic"), transport=forbidden_transport
    )
    outcome = run_synthesis(
        router=router,
        tools=tools,
        target_component="ESP32",
        rev_version="v3.1",
        question="q",
        evidence=evidence,
        rule_hits=[],
    )

    assert len(pairs) == 2
    assert outcome.result.degraded is False
    assert outcome.result.mode == "offline_deterministic"
    assert outcome.tool_events == []


class _FakeCursor:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    async def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows


class _SeededFakeConn:
    def __init__(self, pairs: list[tuple[DocumentRecord, ChunkRecord]]) -> None:
        self._pairs = pairs

    async def execute(self, query: str, params: tuple[Any, ...] = ()) -> _FakeCursor:
        if "SELECT DISTINCT rev_version" in query:
            return _FakeCursor([("v3.1",)])
        if "SELECT c.section_ref" in query:
            return _FakeCursor([(chunk.section_ref,) for _, chunk in self._pairs])
        rows: list[tuple[Any, ...]] = []
        for doc, chunk in self._pairs:
            vec_text = "[" + ",".join(str(x) for x in chunk.embedding) + "]"
            rows.append(
                (
                    doc.doc_id,
                    doc.target_component,
                    doc.doc_category,
                    doc.rev_version,
                    doc.effective_status,
                    chunk.chunk_id,
                    chunk.doc_id,
                    chunk.target_component,
                    chunk.rev_version,
                    chunk.doc_category,
                    chunk.page_num,
                    chunk.section_ref,
                    chunk.content,
                    vec_text,
                )
            )
        return _FakeCursor(rows)


class _RecordingRepo:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.completed: dict[str, Any] | None = None

    async def update_state(self, conn: Any, *, job_id: str, state: Any) -> None:
        return None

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
        raise AssertionError(f"unexpected fail_job: {reason}")


def test_executor_persists_tool_events_and_passes_with_valid_citation() -> None:
    _, pairs = _make_tools()
    conn = _SeededFakeConn(pairs)
    repo = _RecordingRepo()
    responses = [
        _tool_call_envelope([("c1", "lookup_errata_by_code", {"code": "CPU-3.21"})]),
        _final_envelope(
            {
                "findings": ["Confirmed CPU-3.21 FIFO interrupt halt."],
                "citations": [
                    {
                        "doc_id": "esp32-soc-errata-v3.1",
                        "rev_version": "v3.1",
                        "page_num": 15,
                        "section_ref": "3.7 [CPU-3.21] Description",
                        "excerpt": "CPU halts when reading five FIFO registers while interrupted.",
                    }
                ],
                "mode": "spoofed_mode",
            }
        ),
    ]
    idx = {"i": 0}

    def fake_transport(req: HttpRequest) -> str:
        if idx["i"] >= len(responses):
            raise TransportHttpError(500, "unexpected extra call")
        out = responses[idx["i"]]
        idx["i"] += 1
        return out

    router = ModelRouter(_settings(), transport=fake_transport)
    executor = JobExecutor(repo, embedder=HashEmbedder(), router=router)  # type: ignore[arg-type]

    asyncio.run(
        executor.run_job(
            conn,  # type: ignore[arg-type]
            job_id="job-synth-ok",
            job_type="esp32_panic",
            target_component="ESP32",
            rev_version="v3.1",
            input_payload={
                "raw_log": (
                    "Guru Meditation Error: Core 0 panic'ed (CPU-3.21). "
                    "Exception was unhandled.\n"
                    "Core 0 register dump:\n"
                    "PC      : 0x400e14ed  EXCCAUSE: 0x0000001d\n"
                    "EXCVADDR: 0x00000000\n\n"
                    "Backtrace: 0x400e14ed:0x3ffb5030\n"
                ),
                "chip_rev": "v3.0",
                "idf_version": "v4.4.6",
                "release_action": False,
            },
        )
    )

    assert repo.completed is not None
    assert repo.completed["gate_decision"] == "PASS"
    assert repo.completed["result_payload"]["mode"] == "live_llm"
    assert repo.completed["result_payload"]["citations"][0]["page_num"] == 15
    assert repo.completed["result_payload"]["citations_source"] == "synthesis"
    tool_events = [
        ev
        for ev in repo.events
        if ev["step_name"] == "SYNTHESIZE"
        and ev["event_type"] == "tool_called"
        and "tool" in ev["payload"]
    ]
    assert tool_events == [
        {
            "step_name": "SYNTHESIZE",
            "event_type": "tool_called",
            "payload": {
                "tool": "lookup_errata_by_code",
                "arguments": {"code": "CPU-3.21"},
                "ok": True,
                "result_count": 1,
                "step": 1,
            },
        }
    ]


def test_executor_labels_retrieval_citations_when_synthesis_omits_them() -> None:
    _, pairs = _make_tools()
    conn = _SeededFakeConn(pairs)
    repo = _RecordingRepo()

    def fake_transport(req: HttpRequest) -> str:
        return _final_envelope(
            {
                "findings": ["No contradictory evidence found in the excerpt."],
                "citations": [],
                "mode": "live_llm",
            }
        )

    router = ModelRouter(_settings(), transport=fake_transport)
    executor = JobExecutor(repo, embedder=HashEmbedder(), router=router)  # type: ignore[arg-type]

    asyncio.run(
        executor.run_job(
            conn,  # type: ignore[arg-type]
            job_id="job-synth-empty-citations",
            job_type="esp32_panic",
            target_component="ESP32",
            rev_version="v3.1",
            input_payload={
                "raw_log": (
                    "Guru Meditation Error: Core 0 panic'ed (CPU-3.21). "
                    "Exception was unhandled.\n"
                    "Core 0 register dump:\n"
                    "PC      : 0x400e14ed  EXCCAUSE: 0x0000001d\n"
                    "EXCVADDR: 0x00000000\n\n"
                    "Backtrace: 0x400e14ed:0x3ffb5030\n"
                ),
                "chip_rev": "v3.0",
                "idf_version": "v4.4.6",
                "release_action": False,
            },
        )
    )

    assert repo.completed is not None
    payload = repo.completed["result_payload"]
    assert payload["citations_source"] == "retrieval_fallback"
    assert payload["citations"]
    assert all(citation["page_num"] > 0 for citation in payload["citations"])


def test_executor_labels_offline_citations_as_retrieval_fallback() -> None:
    _, pairs = _make_tools()
    conn = _SeededFakeConn(pairs)
    repo = _RecordingRepo()
    router = ModelRouter(_settings(mode="offline_deterministic"))
    executor = JobExecutor(repo, embedder=HashEmbedder(), router=router)  # type: ignore[arg-type]

    asyncio.run(
        executor.run_job(
            conn,  # type: ignore[arg-type]
            job_id="job-offline-citations",
            job_type="esp32_panic",
            target_component="ESP32",
            rev_version="v3.1",
            input_payload={
                "raw_log": (
                    "Guru Meditation Error: Core 0 panic'ed (CPU-3.21). "
                    "Exception was unhandled.\n"
                    "Core 0 register dump:\n"
                    "PC      : 0x400e14ed  EXCCAUSE: 0x0000001d\n"
                    "EXCVADDR: 0x00000000\n\n"
                    "Backtrace: 0x400e14ed:0x3ffb5030\n"
                ),
                "chip_rev": "v3.0",
                "idf_version": "v4.4.6",
                "release_action": False,
            },
        )
    )

    assert repo.completed is not None
    payload = repo.completed["result_payload"]
    assert payload["mode"] == "offline_deterministic"
    assert payload["citations_source"] == "retrieval_fallback"
    assert payload["citations"]


def test_executor_labels_missing_evidence_citations_as_none() -> None:
    conn = _SeededFakeConn([])
    repo = _RecordingRepo()
    router = ModelRouter(_settings(mode="offline_deterministic"))
    executor = JobExecutor(repo, embedder=HashEmbedder(), router=router)  # type: ignore[arg-type]

    asyncio.run(
        executor.run_job(
            conn,  # type: ignore[arg-type]
            job_id="job-no-evidence",
            job_type="esp32_panic",
            target_component="ESP32",
            rev_version="v3.1",
            input_payload={
                "raw_log": (
                    "Guru Meditation Error: Core 0 panic'ed (CPU-3.21). "
                    "Exception was unhandled.\n"
                    "Core 0 register dump:\n"
                    "PC      : 0x400e14ed  EXCCAUSE: 0x0000001d\n"
                    "EXCVADDR: 0x00000000\n\n"
                    "Backtrace: 0x400e14ed:0x3ffb5030\n"
                ),
                "chip_rev": "v3.0",
                "idf_version": "v4.4.6",
                "release_action": False,
            },
        )
    )

    assert repo.completed is not None
    payload = repo.completed["result_payload"]
    assert payload["citations_source"] == "none"
    assert payload["citations"] == []


def test_executor_persists_tool_events_when_step_limit_exceeded() -> None:
    _, pairs = _make_tools()
    conn = _SeededFakeConn(pairs)
    repo = _RecordingRepo()
    responses = [
        _tool_call_envelope([("c1", "get_active_doc_versions", {})]),
        _tool_call_envelope([("c2", "lookup_errata_by_code", {"code": "CPU-3.21"})]),
        _tool_call_envelope([("c3", "search_controlled_docs", {"text": "FIFO"})]),
        _tool_call_envelope([("c4", "search_controlled_docs", {"text": "WDT"})]),
    ]
    idx = {"i": 0}

    def fake_transport(req: HttpRequest) -> str:
        out = responses[idx["i"]]
        idx["i"] += 1
        return out

    router = ModelRouter(_settings(), transport=fake_transport)
    executor = JobExecutor(repo, embedder=HashEmbedder(), router=router)  # type: ignore[arg-type]

    asyncio.run(
        executor.run_job(
            conn,  # type: ignore[arg-type]
            job_id="job-step-limit",
            job_type="esp32_panic",
            target_component="ESP32",
            rev_version="v3.1",
            input_payload={
                "raw_log": (
                    "Guru Meditation Error: Core 0 panic'ed (CPU-3.21). "
                    "Exception was unhandled.\n"
                    "Core 0 register dump:\n"
                    "PC      : 0x400e14ed  EXCCAUSE: 0x0000001d\n"
                    "EXCVADDR: 0x00000000\n\n"
                    "Backtrace: 0x400e14ed:0x3ffb5030\n"
                ),
                "chip_rev": "v3.0",
                "idf_version": "v4.4.6",
                "release_action": False,
            },
        )
    )

    assert repo.completed is not None
    assert repo.completed["gate_decision"] == "FALLBACK"
    tool_events = [
        ev["payload"]
        for ev in repo.events
        if ev["step_name"] == "SYNTHESIZE"
        and ev["event_type"] == "tool_called"
        and "tool" in ev["payload"]
    ]
    assert [ev["step"] for ev in tool_events] == [1, 2, 3, 4]
    assert [ev["ok"] for ev in tool_events] == [True, True, True, False]


def test_executor_persists_tool_events_when_citation_fabricated() -> None:
    _, pairs = _make_tools()
    conn = _SeededFakeConn(pairs)
    repo = _RecordingRepo()
    responses = [
        _tool_call_envelope([("c1", "lookup_errata_by_code", {"code": "CPU-3.21"})]),
        _final_envelope(
            {
                "findings": ["Hallucinated citation page."],
                "citations": [
                    {
                        "doc_id": "esp32-soc-errata-v3.1",
                        "rev_version": "v3.1",
                        "page_num": 999,
                        "section_ref": "3.7 [CPU-3.21] Description",
                        "excerpt": "Fake page",
                    }
                ],
            }
        ),
    ]
    idx = {"i": 0}

    def fake_transport(req: HttpRequest) -> str:
        out = responses[idx["i"]]
        idx["i"] += 1
        return out

    router = ModelRouter(_settings(), transport=fake_transport)
    executor = JobExecutor(repo, embedder=HashEmbedder(), router=router)  # type: ignore[arg-type]

    asyncio.run(
        executor.run_job(
            conn,  # type: ignore[arg-type]
            job_id="job-bad-cite",
            job_type="esp32_panic",
            target_component="ESP32",
            rev_version="v3.1",
            input_payload={
                "raw_log": (
                    "Guru Meditation Error: Core 0 panic'ed (CPU-3.21). "
                    "Exception was unhandled.\n"
                    "Core 0 register dump:\n"
                    "PC      : 0x400e14ed  EXCCAUSE: 0x0000001d\n"
                    "EXCVADDR: 0x00000000\n\n"
                    "Backtrace: 0x400e14ed:0x3ffb5030\n"
                ),
                "chip_rev": "v3.0",
                "idf_version": "v4.4.6",
                "release_action": False,
            },
        )
    )

    assert repo.completed is not None
    assert repo.completed["gate_decision"] == "FALLBACK"
    tool_events = [
        ev["payload"]
        for ev in repo.events
        if ev["step_name"] == "SYNTHESIZE"
        and ev["event_type"] == "tool_called"
        and "tool" in ev["payload"]
    ]
    assert len(tool_events) == 1
    assert tool_events[0]["tool"] == "lookup_errata_by_code"
    assert tool_events[0]["ok"] is True


def test_executor_runs_synthesis_off_event_loop_thread() -> None:
    _, pairs = _make_tools()
    conn = _SeededFakeConn(pairs)
    repo = _RecordingRepo()
    observed_threads: list[int] = []
    main_thread_id = threading.get_ident()

    def slow_transport(req: HttpRequest) -> str:
        observed_threads.append(threading.get_ident())
        time.sleep(0.05)
        return _final_envelope(
            {
                "findings": ["Confirmed CPU-3.21 from initial evidence."],
                "citations": [
                    {
                        "doc_id": "esp32-soc-errata-v3.1",
                        "rev_version": "v3.1",
                        "page_num": 15,
                        "section_ref": "3.7 [CPU-3.21] Description",
                        "excerpt": "CPU halts when reading five FIFO registers while interrupted.",
                    }
                ],
            }
        )

    router = ModelRouter(_settings(), transport=slow_transport)
    executor = JobExecutor(repo, embedder=HashEmbedder(), router=router)  # type: ignore[arg-type]

    async def run_with_ticker() -> int:
        ticks = 0

        async def ticker() -> None:
            nonlocal ticks
            for _ in range(5):
                await asyncio.sleep(0.01)
                ticks += 1

        task = asyncio.create_task(ticker())
        await executor.run_job(
            conn,  # type: ignore[arg-type]
            job_id="job-synth-thread",
            job_type="esp32_panic",
            target_component="ESP32",
            rev_version="v3.1",
            input_payload={
                "raw_log": (
                    "Guru Meditation Error: Core 0 panic'ed (CPU-3.21). "
                    "Exception was unhandled.\n"
                    "Core 0 register dump:\n"
                    "PC      : 0x400e14ed  EXCCAUSE: 0x0000001d\n"
                    "EXCVADDR: 0x00000000\n\n"
                    "Backtrace: 0x400e14ed:0x3ffb5030\n"
                ),
                "chip_rev": "v3.0",
                "idf_version": "v4.4.6",
                "release_action": False,
            },
        )
        await task
        return ticks

    ticks = asyncio.run(run_with_ticker())

    assert ticks >= 2
    assert observed_threads and observed_threads[0] != main_thread_id
    assert repo.completed is not None
    assert repo.completed["gate_decision"] == "PASS"
