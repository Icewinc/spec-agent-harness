"""Bounded read-only tool-calling orchestration for ``SYNTHESIZE``.

In ``offline_deterministic`` mode, no tools are exposed and no network calls
occur. In ``openai_compatible`` mode, the strong model may invoke only the
three read-only controlled-document tools up to a hard cap of three tool-call
steps, with job-bound ``target_component`` and ``rev_version`` injected by the
orchestrator rather than accepted from model arguments. Every model citation
must match a controlled ``(doc_id, rev_version, page_num, section_ref)`` anchor
returned during the run; any violation degrades the synthesis so the gate
enforces ``FALLBACK``.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from services.rd_gate.llm.router import (
    LIVE_MODE,
    OFFLINE_MODE,
    Citation,
    LlmInvocationError,
    ModelRouter,
    SynthesisResult,
    strip_json_fences,
)
from services.rd_gate.retrieval.search import RankedChunk
from services.rd_gate.tools.readonly import ReadOnlyTools

MAX_TOOL_STEPS = 3
ALLOWED_TOOL_NAMES = frozenset(
    {
        "search_controlled_docs",
        "lookup_errata_by_code",
        "get_active_doc_versions",
    }
)

Anchor = tuple[str, str, int, str]


class SearchControlledDocsArgs(BaseModel):
    """Model-facing arguments for ``search_controlled_docs``."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1)
    limit: int = Field(default=5, ge=1, le=10)

    @field_validator("text")
    @classmethod
    def _non_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("text must not be blank")
        return cleaned


class LookupErrataByCodeArgs(BaseModel):
    """Model-facing arguments for ``lookup_errata_by_code``."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1)

    @field_validator("code")
    @classmethod
    def _non_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("code must not be blank")
        return cleaned


class GetActiveDocVersionsArgs(BaseModel):
    """Model-facing arguments for ``get_active_doc_versions`` (no arguments)."""

    model_config = ConfigDict(extra="forbid")


class _SynthesisJsonPayload(BaseModel):
    """Validated JSON answer returned by the synthesis model."""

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


class SynthesisOutcome(BaseModel):
    """Synthesis result paired with per-step ``tool_called`` event payloads."""

    result: SynthesisResult
    tool_events: list[dict[str, Any]] = Field(default_factory=list)


_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_controlled_docs",
            "description": (
                "Search active version-isolated controlled document chunks "
                "bound to the current job component and revision."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": "Search query keywords or symptom phrase.",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 10,
                        "default": 5,
                    },
                },
                "required": ["text"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lookup_errata_by_code",
            "description": (
                "Look up active errata entries matching an errata code for the "
                "current job component and revision."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "Errata code such as CPU-3.21 or WDT-3.15.",
                    },
                },
                "required": ["code"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_active_doc_versions",
            "description": (
                "List active controlled document versions for the current job "
                "component."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            },
        },
    },
]


def _chunk_anchor(chunk: RankedChunk) -> Anchor | None:
    if chunk.page_num <= 0 or not chunk.section_ref.strip():
        return None
    return (chunk.doc_id, chunk.rev_version, chunk.page_num, chunk.section_ref)


def _chunk_to_dict(chunk: RankedChunk) -> dict[str, Any]:
    return {
        "doc_id": chunk.doc_id,
        "rev_version": chunk.rev_version,
        "page_num": chunk.page_num,
        "section_ref": chunk.section_ref,
        "content": chunk.content,
    }


def _degraded(reason: str, events: list[dict[str, Any]]) -> SynthesisOutcome:
    return SynthesisOutcome(
        result=SynthesisResult(
            findings=[reason],
            citations=[],
            mode=LIVE_MODE,
            degraded=True,
        ),
        tool_events=events,
    )


def _parse_final_payload(content: str | None) -> _SynthesisJsonPayload:
    if content is None or not content.strip():
        raise ValueError("final synthesis message had empty content")
    cleaned = strip_json_fences(content)
    data: Any = json.loads(cleaned)
    return _SynthesisJsonPayload.model_validate(data)


def _build_initial_messages(
    *,
    target_component: str,
    rev_version: str,
    question: str,
    evidence: Sequence[RankedChunk],
    rule_hits: Sequence[str],
) -> list[dict[str, Any]]:
    system_prompt = (
        "You are an engineering release gate synthesis assistant bound to "
        f"component '{target_component}' and revision '{rev_version}'. "
        "You may call only the provided read-only tools (hard limit: 3 tool "
        "calls total; stop calling tools as soon as you have relevant excerpts). "
        "When ready, output a single JSON object with keys 'findings' "
        "(non-empty list of strings) and 'citations' (list of objects with "
        "'doc_id', 'rev_version', 'page_num', 'section_ref', 'excerpt'). "
        "Every citation MUST match a controlled document chunk returned by the "
        "tools or supplied evidence verbatim; never fabricate citations."
    )
    user_payload = {
        "target_component": target_component,
        "rev_version": rev_version,
        "question": question,
        "rule_hits": list(rule_hits),
        "initial_evidence": [_chunk_to_dict(item) for item in evidence],
    }
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
    ]


def _execute_tool(
    *,
    name: str,
    raw_arguments: str,
    tools: ReadOnlyTools,
    target_component: str,
    rev_version: str,
    anchors: set[Anchor],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    loaded: Any = json.loads(raw_arguments) if raw_arguments.strip() else {}
    if not isinstance(loaded, dict):
        raise TypeError("tool arguments must be a JSON object")

    if name == "search_controlled_docs":
        search_args = SearchControlledDocsArgs.model_validate(loaded)
        chunks = tools.search_controlled_docs(
            target_component=target_component,
            rev_version=rev_version,
            text=search_args.text,
            limit=search_args.limit,
        )
        for chunk in chunks:
            anchor = _chunk_anchor(chunk)
            if anchor is not None:
                anchors.add(anchor)
        return search_args.model_dump(), [_chunk_to_dict(chunk) for chunk in chunks]

    if name == "lookup_errata_by_code":
        errata_args = LookupErrataByCodeArgs.model_validate(loaded)
        hits = [
            chunk
            for chunk in tools.lookup_errata_by_code(
                errata_args.code, target_component=target_component
            )
            if chunk.rev_version == rev_version
        ]
        for chunk in hits:
            anchor = _chunk_anchor(chunk)
            if anchor is not None:
                anchors.add(anchor)
        return errata_args.model_dump(), [_chunk_to_dict(chunk) for chunk in hits]

    if name == "get_active_doc_versions":
        version_args = GetActiveDocVersionsArgs.model_validate(loaded)
        versions = tools.get_active_doc_versions(target_component=target_component)
        return version_args.model_dump(), [item.model_dump() for item in versions]

    raise ValueError(f"unsupported tool: {name}")


def run_synthesis(
    *,
    router: ModelRouter,
    tools: ReadOnlyTools | None,
    target_component: str,
    rev_version: str,
    question: str,
    evidence: Sequence[RankedChunk],
    rule_hits: Sequence[str],
    max_tool_steps: int = MAX_TOOL_STEPS,
) -> SynthesisOutcome:
    """Run ``SYNTHESIZE`` using either offline deterministic mode or bounded tools."""
    if router.settings.mode == OFFLINE_MODE:
        result = router.synthesize(
            question=question,
            evidence=[item.content for item in evidence],
            rule_hits=list(rule_hits),
        )
        return SynthesisOutcome(result=result, tool_events=[])

    if tools is None:
        return _degraded("read-only tools unavailable for live synthesis", [])

    anchors: set[Anchor] = set()
    for item in evidence:
        anchor = _chunk_anchor(item)
        if anchor is not None:
            anchors.add(anchor)

    messages = _build_initial_messages(
        target_component=target_component,
        rev_version=rev_version,
        question=question,
        evidence=evidence,
        rule_hits=rule_hits,
    )
    tool_events: list[dict[str, Any]] = []
    tool_steps_used = 0

    for _ in range(max_tool_steps + 1):
        try:
            msg = router.chat_completion(
                messages=messages,
                tools=_TOOL_DEFINITIONS,
                tool_choice="auto",
                json_mode=False,
                use_fast_model=False,
            )
        except LlmInvocationError as exc:
            return _degraded(f"model synthesis call failed: {exc}", tool_events)

        if msg.tool_calls:
            messages.append(
                {
                    "role": "assistant",
                    "content": msg.content or "",
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {
                                "name": call.name,
                                "arguments": call.arguments_json,
                            },
                        }
                        for call in msg.tool_calls
                    ],
                }
            )
            for call in msg.tool_calls:
                next_step = tool_steps_used + 1
                raw_dict: dict[str, Any] = {}
                try:
                    loaded_raw = (
                        json.loads(call.arguments_json)
                        if call.arguments_json.strip()
                        else {}
                    )
                    if isinstance(loaded_raw, dict):
                        raw_dict = loaded_raw
                except json.JSONDecodeError:
                    raw_dict = {}

                if next_step > max_tool_steps:
                    tool_events.append(
                        {
                            "tool": call.name,
                            "arguments": raw_dict,
                            "ok": False,
                            "result_count": 0,
                            "step": next_step,
                        }
                    )
                    return _degraded(
                        f"tool call step limit ({max_tool_steps}) exceeded",
                        tool_events,
                    )

                if call.name not in ALLOWED_TOOL_NAMES:
                    tool_events.append(
                        {
                            "tool": call.name,
                            "arguments": raw_dict,
                            "ok": False,
                            "result_count": 0,
                            "step": next_step,
                        }
                    )
                    return _degraded(
                        f"disallowed tool requested: {call.name}", tool_events
                    )

                try:
                    validated_args, results = _execute_tool(
                        name=call.name,
                        raw_arguments=call.arguments_json,
                        tools=tools,
                        target_component=target_component,
                        rev_version=rev_version,
                        anchors=anchors,
                    )
                except (
                    ValidationError,
                    TypeError,
                    ValueError,
                    json.JSONDecodeError,
                ) as exc:
                    tool_events.append(
                        {
                            "tool": call.name,
                            "arguments": raw_dict,
                            "ok": False,
                            "result_count": 0,
                            "step": next_step,
                        }
                    )
                    return _degraded(
                        f"tool validation failed for {call.name}: {exc}",
                        tool_events,
                    )
                except Exception as exc:  # noqa: BLE001 - tool failure must degrade
                    tool_events.append(
                        {
                            "tool": call.name,
                            "arguments": raw_dict,
                            "ok": False,
                            "result_count": 0,
                            "step": next_step,
                        }
                    )
                    return _degraded(
                        f"tool execution failed for {call.name}: {exc}",
                        tool_events,
                    )

                tool_steps_used = next_step
                tool_events.append(
                    {
                        "tool": call.name,
                        "arguments": validated_args,
                        "ok": True,
                        "result_count": len(results),
                        "step": next_step,
                    }
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": json.dumps(results, ensure_ascii=False),
                    }
                )
            continue

        parsed_payload: _SynthesisJsonPayload | None = None
        last_content = msg.content or ""
        try:
            parsed_payload = _parse_final_payload(last_content)
        except (ValidationError, ValueError, json.JSONDecodeError):
            for _ in range(router.settings.max_retries):
                retry_messages = [
                    *messages,
                    {"role": "assistant", "content": last_content},
                    {
                        "role": "user",
                        "content": (
                            "Your previous output failed JSON schema validation. "
                            "Return one valid JSON object with non-empty "
                            "'findings' and 'citations' matching tool outputs."
                        ),
                    },
                ]
                try:
                    retry_msg = router.chat_completion(
                        messages=retry_messages,
                        json_mode=True,
                        use_fast_model=False,
                    )
                    last_content = retry_msg.content or ""
                    parsed_payload = _parse_final_payload(last_content)
                    break
                except (
                    LlmInvocationError,
                    ValidationError,
                    ValueError,
                    json.JSONDecodeError,
                ):
                    continue

        if parsed_payload is None:
            return _degraded("model output failed schema validation", tool_events)

        for citation in parsed_payload.citations:
            key = (
                citation.doc_id,
                citation.rev_version,
                citation.page_num,
                citation.section_ref,
            )
            if key not in anchors:
                return _degraded(
                    "model citation did not match controlled tool anchors",
                    tool_events,
                )

        return SynthesisOutcome(
            result=SynthesisResult(
                findings=parsed_payload.findings,
                citations=parsed_payload.citations,
                mode=LIVE_MODE,
                degraded=False,
            ),
            tool_events=tool_events,
        )

    return _degraded(f"tool call step limit ({max_tool_steps}) exceeded", tool_events)
