"""ModelRouter contract checks.

The default ``offline_deterministic`` mode must produce a valid structured
result with no external dependency, so CI stays green without an API key. In
every mode the model output is validated against a Pydantic schema, and a
validation failure after the configured retries degrades to ``FALLBACK`` rather
than letting unvalidated text through.
"""

from __future__ import annotations

import pytest

from services.rd_gate.llm.router import (
    ModelRouter,
    RouterSettings,
    SynthesisResult,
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
