"""Model router for synthesis and bounded structured extraction.

The default mode is ``offline_deterministic``: it produces a schema-valid
result from the supplied evidence with no external call, so CI and local runs
need no API key. When configured for ``openai_compatible``, requests go through
the injected transport (or standard-library ``urllib``) to ``/chat/completions``.
Every model answer is validated against a Pydantic schema; a validation or
transport failure after the configured retries degrades rather than letting
unvalidated text reach the gate.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

OFFLINE_MODE = "offline_deterministic"
OPENAI_MODE = "openai_compatible"
LIVE_MODE = "live_llm"
VALID_MODES = (OFFLINE_MODE, OPENAI_MODE)

FailureKind = Literal["schema", "grounding", "timeout", "other"]

_JSON_FALLBACK_INSTRUCTION = (
    "Respond with a single valid JSON object only, without markdown fences."
)

ModelT = TypeVar("ModelT", bound=BaseModel)


@dataclass(frozen=True)
class StructuredCallDiagnostics(Generic[ModelT]):
    """Outcome of a structured-output call with failure category and raw text."""

    parsed: ModelT | None = None
    failure_kind: FailureKind | None = None
    failure_detail: str | None = None
    raw_output: str | None = None


@dataclass(frozen=True)
class HttpRequest:
    """Outgoing HTTP POST request passed to a transport callable."""

    url: str
    headers: dict[str, str]
    body: dict[str, Any]
    timeout_seconds: int


class TransportHttpError(RuntimeError):
    """Non-2xx HTTP response returned by an OpenAI-compatible gateway."""

    def __init__(self, status_code: int, response_body: str = "") -> None:
        super().__init__(f"HTTP {status_code}: {response_body}")
        self.status_code = status_code
        self.response_body = response_body


class LlmInvocationError(RuntimeError):
    """Raised when an OpenAI-compatible call exhausts its retry budget."""


class ToolCallRequest(BaseModel):
    """A single function-call request emitted by the assistant."""

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    arguments_json: str


class ChatCompletionMessage(BaseModel):
    """Parsed assistant message from an OpenAI-compatible response."""

    content: str | None = None
    tool_calls: list[ToolCallRequest] = Field(default_factory=list)


class Citation(BaseModel):
    """A page-anchored reference to a controlled document."""

    model_config = ConfigDict(extra="forbid")

    doc_id: str = Field(min_length=1)
    rev_version: str = Field(min_length=1)
    page_num: int = Field(gt=0)
    section_ref: str = Field(min_length=1)
    excerpt: str = Field(min_length=1)


class SynthesisResult(BaseModel):
    """Validated model output for the synthesis step."""

    model_config = ConfigDict(extra="forbid")

    findings: list[str] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    mode: str = Field(min_length=1)
    degraded: bool = False

    @field_validator("findings")
    @classmethod
    def _check_findings(cls, value: list[str]) -> list[str]:
        return [item for item in value if item.strip()]


class _LlmSynthesisPayload(BaseModel):
    """Schema enforced on model-produced synthesis JSON."""

    model_config = ConfigDict(extra="forbid")

    findings: list[str] = Field(min_length=1)
    citations: list[Citation] = Field(default_factory=list)
    mode: str | None = None
    degraded: bool | None = None

    @field_validator("findings")
    @classmethod
    def _check_findings(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value if item.strip()]
        if not cleaned:
            raise ValueError("findings must contain at least one non-empty item")
        return cleaned


class RouterSettings(BaseModel):
    """Environment-backed router configuration."""

    mode: str = OFFLINE_MODE
    base_url: str = ""
    api_key: str = ""
    model_fast: str = "offline-fast"
    model_strong: str = "offline-strong"
    timeout_seconds: int = Field(default=30, gt=0)
    max_retries: int = Field(default=1, ge=0)

    @field_validator("mode")
    @classmethod
    def _check_mode(cls, value: str) -> str:
        if value not in VALID_MODES:
            raise ValueError(f"mode must be one of {VALID_MODES}, got {value!r}")
        return value


def load_settings() -> RouterSettings:
    """Read router settings from the environment."""

    def _int(name: str, default: int) -> int:
        raw = os.environ.get(name, "").strip()
        if not raw:
            return default
        try:
            return int(raw)
        except ValueError:
            return default

    return RouterSettings(
        mode=os.environ.get("RD_GATE_LLM_MODE", "").strip() or OFFLINE_MODE,
        base_url=os.environ.get("RD_GATE_LLM_BASE_URL", "").strip(),
        api_key=os.environ.get("RD_GATE_LLM_API_KEY", "").strip(),
        model_fast=os.environ.get("RD_GATE_MODEL_FAST", "").strip() or "offline-fast",
        model_strong=os.environ.get("RD_GATE_MODEL_STRONG", "").strip()
        or "offline-strong",
        timeout_seconds=_int("RD_GATE_LLM_TIMEOUT_SECONDS", 30),
        max_retries=_int("RD_GATE_LLM_MAX_RETRIES", 1),
    )


def _urllib_transport(request: HttpRequest) -> str:
    """Send a JSON POST request using standard-library ``urllib``."""
    data = json.dumps(request.body).encode("utf-8")
    req = urllib.request.Request(
        request.url,
        data=data,
        headers=request.headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=request.timeout_seconds) as resp:
            status = getattr(resp, "status", 200)
            raw_bytes: bytes = resp.read()
            raw = raw_bytes.decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace") if exc.fp else str(exc)
        raise TransportHttpError(exc.code, detail) from exc
    if status < 200 or status >= 300:
        raise TransportHttpError(status, raw)
    return raw


def _is_response_format_rejected(exc: Exception) -> bool:
    if isinstance(exc, TransportHttpError):
        status = exc.status_code
        text = exc.response_body.lower()
    elif isinstance(exc, urllib.error.HTTPError):
        status = exc.code
        text = str(exc).lower()
    else:
        return False
    return status in (400, 422) and ("response_format" in text or "json_object" in text)


def _append_json_instruction(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    updated = [dict(item) for item in messages]
    if updated and updated[0].get("role") == "system":
        existing = str(updated[0].get("content", "")).strip()
        if _JSON_FALLBACK_INSTRUCTION not in existing:
            updated[0]["content"] = (
                f"{existing}\n\n{_JSON_FALLBACK_INSTRUCTION}".strip()
            )
        return updated
    return [{"role": "system", "content": _JSON_FALLBACK_INSTRUCTION}, *updated]


def strip_json_fences(raw: str) -> str:
    """Strip optional markdown code fences around a JSON object."""
    text = raw.strip()
    if not text.startswith("```"):
        return raw
    lines = text.splitlines()
    if len(lines) >= 2 and lines[0].startswith("```") and lines[-1].strip() == "```":
        return "\n".join(lines[1:-1]).strip()
    return raw


def _parse_openai_message(raw_response: str) -> ChatCompletionMessage:
    parsed: Any = json.loads(raw_response)
    if not isinstance(parsed, dict):
        raise TypeError("OpenAI response must be a JSON object")
    choices = parsed.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ValueError("OpenAI response missing non-empty 'choices'")
    first = choices[0]
    if not isinstance(first, dict) or not isinstance(first.get("message"), dict):
        raise TypeError("OpenAI response missing 'choices[0].message'")
    message = first["message"]

    raw_content = message.get("content")
    content: str | None
    if raw_content is None:
        content = None
    elif isinstance(raw_content, str):
        content = raw_content
    else:
        raise TypeError("OpenAI assistant message 'content' must be a string or null")

    raw_calls = message.get("tool_calls") or []
    if not isinstance(raw_calls, list):
        raise TypeError("OpenAI assistant message 'tool_calls' must be a list")

    tool_calls: list[ToolCallRequest] = []
    for item in raw_calls:
        if not isinstance(item, dict):
            raise TypeError("tool_call entry must be an object")
        call_id = str(item.get("id", "")).strip()
        func = item.get("function")
        if not isinstance(func, dict):
            raise TypeError("tool_call missing 'function'")
        name = str(func.get("name", "")).strip()
        raw_args = func.get("arguments", "{}")
        if isinstance(raw_args, dict):
            arguments_json = json.dumps(raw_args)
        elif isinstance(raw_args, str):
            arguments_json = raw_args
        else:
            raise TypeError("tool_call 'function.arguments' must be string or object")
        tool_calls.append(
            ToolCallRequest(id=call_id, name=name, arguments_json=arguments_json)
        )

    if (content is None or not content.strip()) and not tool_calls:
        raise ValueError("OpenAI assistant message contained neither content nor tools")

    return ChatCompletionMessage(content=content, tool_calls=tool_calls)


def _offline_result(evidence: list[str]) -> SynthesisResult:
    """Build a deterministic, schema-valid result from the supplied evidence."""
    findings = [
        f"offline deterministic synthesis over {len(evidence)} evidence item(s)"
    ]
    findings.extend(f"evidence: {item}" for item in evidence)
    return SynthesisResult(
        findings=findings,
        citations=[],
        mode=OFFLINE_MODE,
        degraded=False,
    )


def _build_synthesis_messages(
    *, question: str, evidence: list[str], rule_hits: list[str]
) -> list[dict[str, Any]]:
    system_prompt = (
        "You are a hardware/firmware release gate synthesis assistant. "
        "Return a single JSON object with keys 'findings' (non-empty list of "
        "strings) and 'citations' (list of objects with 'doc_id', "
        "'rev_version', 'page_num', 'section_ref', 'excerpt'). "
        "Never invent citations or override deterministic rule hits."
    )
    user_payload = {
        "question": question,
        "rule_hits": rule_hits,
        "evidence": evidence,
    }
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
    ]


class ModelRouter:
    """Routes synthesis and structured extraction to the configured model mode."""

    def __init__(
        self,
        settings: RouterSettings,
        transport: Callable[[HttpRequest], str] | None = None,
    ) -> None:
        if settings.mode == OPENAI_MODE:
            if not settings.base_url:
                raise ValueError("openai_compatible mode requires RD_GATE_LLM_BASE_URL")
            if not settings.api_key:
                raise ValueError("openai_compatible mode requires RD_GATE_LLM_API_KEY")
        self._settings = settings
        self._transport = transport if transport is not None else _urllib_transport
        self._json_mode_supported = True

    @property
    def settings(self) -> RouterSettings:
        """Return the active router settings."""
        return self._settings

    def _effective_output_mode(self) -> str:
        return LIVE_MODE if self._settings.mode == OPENAI_MODE else OFFLINE_MODE

    def _post_chat_once(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        json_mode: bool = False,
        use_fast_model: bool = False,
    ) -> ChatCompletionMessage:
        url = f"{self._settings.base_url.rstrip('/')}/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._settings.api_key}",
        }
        model = (
            self._settings.model_fast if use_fast_model else self._settings.model_strong
        )

        active_messages = messages
        use_response_format = json_mode and self._json_mode_supported and not tools
        if json_mode and not self._json_mode_supported:
            active_messages = _append_json_instruction(messages)

        body: dict[str, Any] = {
            "model": model,
            "messages": active_messages,
            "temperature": 0,
        }
        if tools:
            body["tools"] = tools
            if tool_choice is not None:
                body["tool_choice"] = tool_choice
        if use_response_format:
            body["response_format"] = {"type": "json_object"}

        request = HttpRequest(
            url=url,
            headers=headers,
            body=body,
            timeout_seconds=self._settings.timeout_seconds,
        )
        try:
            raw_response = self._transport(request)
        except Exception as exc:
            if use_response_format and _is_response_format_rejected(exc):
                # Some OpenAI-compatible gateways reject response_format; degrade
                # explicitly to prompt-enforced JSON without burning retry budget.
                self._json_mode_supported = False
                fallback_body: dict[str, Any] = {
                    "model": model,
                    "messages": _append_json_instruction(messages),
                    "temperature": 0,
                }
                if tools:
                    fallback_body["tools"] = tools
                    if tool_choice is not None:
                        fallback_body["tool_choice"] = tool_choice
                raw_response = self._transport(
                    HttpRequest(
                        url=url,
                        headers=headers,
                        body=fallback_body,
                        timeout_seconds=self._settings.timeout_seconds,
                    )
                )
            else:
                raise

        return _parse_openai_message(raw_response)

    def chat_completion(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        json_mode: bool = False,
        use_fast_model: bool = False,
    ) -> ChatCompletionMessage:
        """Send one chat-completion turn with bounded retry on transport errors."""
        if self._settings.mode != OPENAI_MODE:
            raise LlmInvocationError(
                "chat_completion is disabled in offline_deterministic mode"
            )

        attempts = 1 + self._settings.max_retries
        last_error: Exception | None = None
        for _ in range(attempts):
            try:
                return self._post_chat_once(
                    messages=messages,
                    tools=tools,
                    tool_choice=tool_choice,
                    json_mode=json_mode,
                    use_fast_model=use_fast_model,
                )
            except (
                TransportHttpError,
                urllib.error.URLError,
                TimeoutError,
                OSError,
                TypeError,
                ValueError,
                json.JSONDecodeError,
            ) as exc:
                last_error = exc
                continue

        raise LlmInvocationError(f"OpenAI-compatible call failed: {last_error}")

    def complete_structured_with_diagnostics(
        self,
        *,
        messages: list[dict[str, Any]],
        response_model: type[ModelT],
        use_fast_model: bool = False,
        validator: Callable[[ModelT], None] | None = None,
    ) -> StructuredCallDiagnostics[ModelT]:
        """Request JSON structured output and return parsed model or failure info."""
        if self._settings.mode != OPENAI_MODE:
            return StructuredCallDiagnostics(
                parsed=None,
                failure_kind="other",
                failure_detail="structured output disabled in offline_deterministic mode",
            )

        attempts = 1 + self._settings.max_retries
        last_kind: FailureKind = "other"
        last_detail: str | None = None
        last_raw: str | None = None

        for _ in range(attempts):
            raw_content: str | None = None
            try:
                msg = self._post_chat_once(
                    messages=messages,
                    json_mode=True,
                    use_fast_model=use_fast_model,
                )
            except TimeoutError as exc:
                last_kind = "timeout"
                last_detail = str(exc) or "request timed out"
                continue
            except (TransportHttpError, urllib.error.URLError, OSError) as exc:
                last_kind = "other"
                last_detail = str(exc)
                continue
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                last_kind = "schema"
                last_detail = str(exc)
                continue

            raw_content = msg.content
            last_raw = raw_content
            try:
                if raw_content is None:
                    raise ValueError("structured output response had no content")
                cleaned = strip_json_fences(raw_content)
                data: Any = json.loads(cleaned)
                parsed = response_model.model_validate(data)
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                last_kind = "schema"
                last_detail = str(exc)
                continue

            if validator is not None:
                try:
                    validator(parsed)
                except (TypeError, ValueError) as exc:
                    last_kind = "grounding"
                    last_detail = str(exc)
                    continue

            return StructuredCallDiagnostics(
                parsed=parsed,
                raw_output=raw_content,
            )

        return StructuredCallDiagnostics(
            parsed=None,
            failure_kind=last_kind,
            failure_detail=last_detail,
            raw_output=last_raw,
        )

    def complete_structured(
        self,
        *,
        messages: list[dict[str, Any]],
        response_model: type[ModelT],
        use_fast_model: bool = False,
        validator: Callable[[ModelT], None] | None = None,
    ) -> ModelT | None:
        """Request JSON structured output and validate it, returning None on failure."""
        return self.complete_structured_with_diagnostics(
            messages=messages,
            response_model=response_model,
            use_fast_model=use_fast_model,
            validator=validator,
        ).parsed

    def synthesize(
        self,
        *,
        question: str,
        evidence: list[str],
        rule_hits: list[str],
        raw_response_provider: Callable[[], str] | None = None,
    ) -> SynthesisResult:
        """Produce a validated synthesis result.

        ``raw_response_provider`` exists so tests can inject a raw model answer;
        when omitted in ``offline_deterministic`` mode, no network call occurs.
        Model-reported ``mode`` is never trusted and is overwritten by the
        router's active mode.
        """
        expected_mode = self._effective_output_mode()

        if raw_response_provider is not None:
            attempts = 1 + self._settings.max_retries
            for _ in range(attempts):
                try:
                    raw = raw_response_provider()
                    parsed = _LlmSynthesisPayload.model_validate_json(raw)
                    return SynthesisResult(
                        findings=parsed.findings,
                        citations=parsed.citations,
                        mode=expected_mode,
                        degraded=False,
                    )
                except (ValueError, json.JSONDecodeError):
                    continue
            return SynthesisResult(
                findings=["model output failed schema validation"],
                citations=[],
                mode=expected_mode,
                degraded=True,
            )

        if self._settings.mode == OFFLINE_MODE:
            return _offline_result(evidence)

        messages = _build_synthesis_messages(
            question=question, evidence=evidence, rule_hits=rule_hits
        )
        parsed_live = self.complete_structured(
            messages=messages,
            response_model=_LlmSynthesisPayload,
            use_fast_model=False,
        )
        if parsed_live is not None:
            return SynthesisResult(
                findings=parsed_live.findings,
                citations=parsed_live.citations,
                mode=LIVE_MODE,
                degraded=False,
            )

        # An unvalidated answer must never reach the gate as a conclusion, so
        # the router degrades instead of forwarding it.
        return SynthesisResult(
            findings=["model output failed schema validation"],
            citations=[],
            mode=LIVE_MODE,
            degraded=True,
        )
