"""ModelRouter contract checks.

The default ``offline_deterministic`` mode must produce a valid structured
result with no external dependency, so CI stays green without an API key. In
every mode the model output is validated against a Pydantic schema, and a
validation failure after the configured retries degrades to ``FALLBACK`` rather
than letting unvalidated text through.
"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from typing import Any, Self

import pytest

from services.rd_gate.llm.router import (
    HttpRequest,
    ModelRouter,
    RouterSettings,
    SynthesisResult,
    TransportHttpError,
    load_settings,
)


def _settings(**overrides: object) -> RouterSettings:
    base: dict[str, object] = {
        "mode": "offline_deterministic",
        "base_url": "",
        "api_key": "",
        "model_fast": "fast-model",
        "model_strong": "strong-model",
        "timeout_seconds": 30,
        "max_retries": 1,
    }
    base.update(overrides)
    return RouterSettings(**base)  # type: ignore[arg-type]


def test_default_mode_is_offline_deterministic() -> None:
    settings = _settings()

    assert settings.mode == "offline_deterministic"


def test_offline_mode_needs_no_api_key() -> None:
    router = ModelRouter(_settings())

    result = router.synthesize(
        question="why did the board reset",
        evidence=["[doc] page 15: CPU-3.21"],
        rule_hits=[],
    )

    assert isinstance(result, SynthesisResult)
    assert result.mode == "offline_deterministic"


def test_offline_synthesis_cites_supplied_evidence() -> None:
    router = ModelRouter(_settings())

    result = router.synthesize(
        question="why did the board reset",
        evidence=["[doc] page 15: CPU-3.21"],
        rule_hits=[],
    )

    assert result.findings, "offline synthesis must produce a finding"


def test_offline_synthesis_is_deterministic() -> None:
    router = ModelRouter(_settings())
    payload = {
        "question": "why did the board reset",
        "evidence": ["[doc] page 15: CPU-3.21"],
        "rule_hits": [],
    }

    assert router.synthesize(**payload) == router.synthesize(**payload)  # type: ignore[arg-type]


def test_offline_synthesis_never_reports_live_llm_mode() -> None:
    router = ModelRouter(_settings())

    result = router.synthesize(question="q", evidence=["e"], rule_hits=[])

    assert result.mode == "offline_deterministic"


def test_router_rejects_unknown_mode() -> None:
    with pytest.raises(ValueError):
        _settings(mode="not-a-mode")


def test_openai_mode_requires_base_url() -> None:
    with pytest.raises(ValueError):
        ModelRouter(_settings(mode="openai_compatible", base_url=""))


def test_openai_mode_requires_api_key() -> None:
    with pytest.raises(ValueError):
        ModelRouter(
            _settings(mode="openai_compatible", base_url="http://x", api_key="")
        )


def test_synthesis_result_validates_citation_shape() -> None:
    result = SynthesisResult.model_validate(
        {
            "findings": ["CPU-3.21 explains the halt"],
            "citations": [
                {
                    "doc_id": "esp32-soc-errata-v3.1",
                    "rev_version": "v3.1",
                    "page_num": 15,
                    "section_ref": "3.7 [CPU-3.21] Description",
                    "excerpt": "When the CPU attempts to read five FIFO registers",
                }
            ],
            "mode": "offline_deterministic",
        }
    )

    assert result.citations[0].page_num == 15


def test_synthesis_result_rejects_missing_page_number() -> None:
    with pytest.raises(ValueError):
        SynthesisResult.model_validate(
            {
                "findings": ["x"],
                "citations": [
                    {
                        "doc_id": "d",
                        "rev_version": "v1",
                        "section_ref": "s",
                        "excerpt": "e",
                    }
                ],
                "mode": "offline_deterministic",
            }
        )


def test_validation_failure_degrades_to_fallback_after_retries() -> None:
    """An unvalidated model answer must never reach the gate as a conclusion."""
    router = ModelRouter(_settings())

    result = router.synthesize(
        question="q",
        evidence=["e"],
        rule_hits=[],
        raw_response_provider=lambda: "not json at all",
    )

    assert result.degraded is True
    assert result.mode == "offline_deterministic"


def test_router_retries_before_degrading() -> None:
    attempts = {"count": 0}

    def flaky() -> str:
        attempts["count"] += 1
        return "still not json"

    router = ModelRouter(_settings(max_retries=1))

    router.synthesize(
        question="q", evidence=["e"], rule_hits=[], raw_response_provider=flaky
    )

    assert attempts["count"] == 2, "one initial attempt plus one retry"


def test_valid_raw_response_is_accepted() -> None:
    payload = (
        '{"findings": ["CPU-3.21"], "citations": [{"doc_id": "d", '
        '"rev_version": "v3.1", "page_num": 15, "section_ref": "s", '
        '"excerpt": "e"}], "mode": "offline_deterministic"}'
    )
    router = ModelRouter(_settings())

    result = router.synthesize(
        question="q",
        evidence=["e"],
        rule_hits=[],
        raw_response_provider=lambda: payload,
    )

    assert result.degraded is False
    assert result.citations[0].doc_id == "d"


def test_load_settings_reads_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RD_GATE_LLM_MODE", "offline_deterministic")
    monkeypatch.setenv("RD_GATE_MODEL_FAST", "tiny")
    monkeypatch.setenv("RD_GATE_MODEL_STRONG", "big")
    monkeypatch.setenv("RD_GATE_LLM_TIMEOUT_SECONDS", "12")
    monkeypatch.setenv("RD_GATE_LLM_MAX_RETRIES", "3")

    settings = load_settings()

    assert settings.model_fast == "tiny"
    assert settings.model_strong == "big"
    assert settings.timeout_seconds == 12
    assert settings.max_retries == 3


def test_load_settings_defaults_are_offline_and_safe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (
        "RD_GATE_LLM_MODE",
        "RD_GATE_LLM_BASE_URL",
        "RD_GATE_LLM_API_KEY",
        "RD_GATE_MODEL_FAST",
        "RD_GATE_MODEL_STRONG",
        "RD_GATE_LLM_TIMEOUT_SECONDS",
        "RD_GATE_LLM_MAX_RETRIES",
    ):
        monkeypatch.delenv(name, raising=False)

    settings = load_settings()

    assert settings.mode == "offline_deterministic"
    assert settings.timeout_seconds == 30
    assert settings.max_retries == 1


def _openai_envelope(content: str) -> str:
    return json.dumps(
        {
            "id": "chatcmpl-test",
            "choices": [
                {"index": 0, "message": {"role": "assistant", "content": content}}
            ],
        }
    )


def test_openai_mode_sends_expected_http_request_and_forces_live_mode() -> None:
    captured: list[HttpRequest] = []

    def fake_transport(req: HttpRequest) -> str:
        captured.append(req)
        payload = json.dumps(
            {
                "findings": ["CPU-3.21 explains the halt"],
                "citations": [
                    {
                        "doc_id": "esp32-soc-errata-v3.1",
                        "rev_version": "v3.1",
                        "page_num": 15,
                        "section_ref": "3.7 [CPU-3.21] Description",
                        "excerpt": "FIFO read",
                    }
                ],
                "mode": "offline_deterministic",
            }
        )
        return _openai_envelope(payload)

    router = ModelRouter(
        _settings(
            mode="openai_compatible",
            base_url="http://gateway.example.invalid/v1/",
            api_key="test-key",
            model_strong="strong-test",
            timeout_seconds=15,
        ),
        transport=fake_transport,
    )

    result = router.synthesize(
        question="why did CPU halt",
        evidence=["FIFO read"],
        rule_hits=[],
    )

    assert len(captured) == 1
    req = captured[0]
    assert req.url == "http://gateway.example.invalid/v1/chat/completions"
    assert req.headers["Authorization"] == "Bearer test-key"
    assert req.headers["Content-Type"] == "application/json"
    assert req.body["model"] == "strong-test"
    assert req.body["temperature"] == 0
    assert req.body["response_format"] == {"type": "json_object"}
    assert isinstance(req.body["messages"], list) and len(req.body["messages"]) == 2
    assert req.timeout_seconds == 15

    assert result.degraded is False
    assert result.mode == "live_llm"
    assert result.findings == ["CPU-3.21 explains the halt"]
    assert result.citations[0].page_num == 15


def test_openai_mode_falls_back_when_gateway_rejects_response_format() -> None:
    seen_bodies: list[dict[str, object]] = []

    def fake_transport(req: HttpRequest) -> str:
        seen_bodies.append(req.body)
        if "response_format" in req.body:
            raise TransportHttpError(
                400, "response_format json_object is not supported"
            )
        return _openai_envelope(
            json.dumps({"findings": ["verified finding"], "citations": []})
        )

    router = ModelRouter(
        _settings(
            mode="openai_compatible",
            base_url="http://gateway.example.invalid/v1",
            api_key="test-key",
            max_retries=0,
        ),
        transport=fake_transport,
    )

    result = router.synthesize(question="q", evidence=["e"], rule_hits=[])

    assert result.degraded is False
    assert result.mode == "live_llm"
    assert len(seen_bodies) == 2
    assert "response_format" in seen_bodies[0]
    assert "response_format" not in seen_bodies[1]


@pytest.mark.parametrize(
    "failure",
    [
        lambda: (_ for _ in ()).throw(TimeoutError("timed out")),
        lambda: (_ for _ in ()).throw(TransportHttpError(502, "bad gateway")),
        lambda: _openai_envelope("not valid json"),
        lambda: _openai_envelope('{"findings": []}'),
    ],
)
def test_openai_mode_retries_and_degrades_on_failure(failure: object) -> None:
    calls = {"count": 0}

    def flaky_transport(req: HttpRequest) -> str:
        calls["count"] += 1
        fn = failure
        assert callable(fn)
        return str(fn())

    router = ModelRouter(
        _settings(
            mode="openai_compatible",
            base_url="http://gateway.example.invalid/v1",
            api_key="test-key",
            max_retries=1,
        ),
        transport=flaky_transport,
    )

    result = router.synthesize(question="q", evidence=["e"], rule_hits=[])

    assert calls["count"] == 2
    assert result.degraded is True
    assert result.mode == "live_llm"
    assert result.citations == []


def test_offline_mode_never_calls_transport() -> None:
    def forbidden_transport(req: HttpRequest) -> str:
        raise AssertionError("offline mode must never invoke network transport")

    router = ModelRouter(
        _settings(mode="offline_deterministic"), transport=forbidden_transport
    )
    result = router.synthesize(question="q", evidence=["e"], rule_hits=[])

    assert result.degraded is False
    assert result.mode == "offline_deterministic"


def test_default_urllib_transport_sends_request_and_parses_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    class _FakeUrlopenResponse:
        status = 200

        def __init__(self, body: bytes) -> None:
            self._body = body

        def read(self) -> bytes:
            return self._body

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    def fake_urlopen(req: urllib.request.Request, timeout: int = 0) -> Any:
        seen["url"] = req.full_url
        seen["headers"] = dict(req.header_items())
        seen["timeout"] = timeout
        seen["body"] = json.loads((req.data or b"{}").decode("utf-8"))
        return _FakeUrlopenResponse(
            _openai_envelope(
                json.dumps({"findings": ["urllib ok"], "citations": []})
            ).encode("utf-8")
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    router = ModelRouter(
        _settings(
            mode="openai_compatible",
            base_url="http://gateway.example.invalid/v1",
            api_key="urllib-secret",
            model_strong="strong-test",
            timeout_seconds=17,
        )
    )

    result = router.synthesize(question="q", evidence=["e"], rule_hits=[])

    assert result.degraded is False
    assert result.mode == "live_llm"
    assert result.findings == ["urllib ok"]
    assert seen["url"] == "http://gateway.example.invalid/v1/chat/completions"
    assert seen["headers"]["Authorization"] == "Bearer urllib-secret"
    assert seen["headers"]["Content-type"] == "application/json"
    assert seen["timeout"] == 17
    assert seen["body"]["model"] == "strong-test"


def test_default_urllib_transport_maps_http_error_and_degrades(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"n": 0}

    def failing_urlopen(req: urllib.request.Request, timeout: int = 0) -> Any:
        calls["n"] += 1
        raise urllib.error.HTTPError(
            req.full_url,
            502,
            "Bad Gateway",
            hdrs=None,  # type: ignore[arg-type]
            fp=io.BytesIO(b"upstream gateway error"),
        )

    monkeypatch.setattr(urllib.request, "urlopen", failing_urlopen)
    router = ModelRouter(
        _settings(
            mode="openai_compatible",
            base_url="http://gateway.example.invalid/v1",
            api_key="urllib-secret",
            max_retries=1,
        )
    )

    result = router.synthesize(question="q", evidence=["e"], rule_hits=[])

    assert calls["n"] == 2
    assert result.degraded is True
    assert result.mode == "live_llm"
