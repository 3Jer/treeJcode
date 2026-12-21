"""Anthropic Messages API streaming and Extended Thinking."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

import httpx

from treejcode.llm._http import (
    HTTPStreamingClient,
    _decode_object,
    _decode_tool_arguments,
    stream_error,
)
from treejcode.llm.base import (
    ErrorEvent,
    MessageDoneEvent,
    StreamEvent,
    TextDeltaEvent,
    ThinkingDeltaEvent,
    ThinkingSignatureEvent,
    ToolUseEvent,
    UsageEvent,
)
from treejcode.llm.sse import iter_sse_events
from treejcode.session.models import Message, ThinkingBlock, TokenUsage


class AnthropicClient(HTTPStreamingClient):
    @property
    def provider_name(self) -> str:
        return "anthropic"

    def stream_chat(
        self,
        *,
        system_prompt: str | None,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        model: str | None = None,
    ) -> AsyncGenerator[StreamEvent, None]:
        payload: dict[str, Any] = {
            "model": model or self.model_name,
            "max_tokens": self.effective_max_tokens(max_tokens),
            "stream": True,
            "messages": [_serialize_message(message) for message in messages],
        }
        if system_prompt:
            payload["system"] = system_prompt
        if tools:
            payload["tools"] = list(tools)
        if self._config.prompt_caching:
            marker = {"type": "ephemeral"}
            if tools:
                payload["tools"][-1] = {**deepcopy(tools[-1]), "cache_control": marker}
            if system_prompt:
                payload["system"] = [
                    {"type": "text", "text": system_prompt, "cache_control": marker}
                ]
            if messages:
                for block in reversed(payload["messages"][-1]["content"]):
                    if block["type"] in ("tool_use", "tool_result") or (
                        block["type"] == "text" and block["text"]
                    ):
                        block["cache_control"] = marker
                        break
        if self._config.thinking_enabled:
            payload["thinking"] = {
                "type": "enabled",
                "budget_tokens": self._config.thinking_budget,
            }
        headers = {
            "content-type": "application/json",
            "x-api-key": self._config.api_key,
            "anthropic-version": "2023-06-01",
        }
        return self._stream_request("/messages", headers, payload, _stream_events)


def _serialize_message(message: Message) -> dict[str, Any]:
    content = [
        block.model_dump(exclude_none=True)
        for block in message.content
        if not (isinstance(block, ThinkingBlock) and block.is_partial)
    ]
    if not content and message.content:
        content = [{"type": "text", "text": "[Response interrupted]"}]
    return {"role": message.role, "content": content}


@dataclass
class _PendingTool:
    id: str
    name: str
    initial_input: dict[str, Any]
    parts: list[str] = field(default_factory=list)


async def _stream_events(response: httpx.Response) -> AsyncGenerator[StreamEvent, None]:
    active_blocks: dict[int, str] = {}
    pending_tools: dict[int, _PendingTool] = {}
    counters: dict[str, int] = {}
    stop_reason: str | None = None

    async for frame in iter_sse_events(response):
        if frame.event == "ping":
            continue
        chunk = _decode_object(frame.data)
        match chunk.get("type", frame.event):
            case "message_start":
                counters.update(chunk["message"].get("usage") or {})
                usage = _usage(counters)
                yield UsageEvent(usage=usage)
            case "content_block_start":
                index = chunk["index"]
                block = chunk["content_block"]
                active_blocks[index] = block["type"]
                if block["type"] == "thinking":
                    if block.get("thinking"):
                        yield ThinkingDeltaEvent(delta=block["thinking"], block_index=index)
                    if block.get("signature"):
                        yield ThinkingSignatureEvent(
                            signature=block["signature"], block_index=index
                        )
                elif block["type"] == "text" and block.get("text"):
                    yield TextDeltaEvent(delta=block["text"], block_index=index)
                elif block["type"] == "tool_use":
                    initial = block.get("input", {})
                    if not isinstance(initial, dict):
                        # The frame decoder has already consumed the original JSON text.
                        initial = _decode_tool_arguments(json.dumps(initial, ensure_ascii=False))
                    pending_tools[index] = _PendingTool(block["id"], block["name"], initial)
            case "content_block_delta":
                index = chunk["index"]
                delta = chunk["delta"]
                expected = active_blocks.get(index)
                match delta["type"]:
                    case "thinking_delta" if expected in (None, "thinking"):
                        yield ThinkingDeltaEvent(delta=delta["thinking"], block_index=index)
                    case "signature_delta" if expected in (None, "thinking"):
                        yield ThinkingSignatureEvent(
                            signature=delta["signature"], block_index=index
                        )
                    case "text_delta" if expected in (None, "text"):
                        yield TextDeltaEvent(delta=delta["text"], block_index=index)
                    case "input_json_delta" if index in pending_tools:
                        pending_tools[index].parts.append(delta["partial_json"])
            case "content_block_stop":
                index = chunk["index"]
                active_blocks.pop(index, None)
                tool = pending_tools.pop(index, None)
                if tool is not None:
                    raw = "".join(tool.parts)
                    params = _decode_tool_arguments(raw) if raw.strip() else tool.initial_input
                    yield ToolUseEvent(id=tool.id, name=tool.name, input=params, block_index=index)
            case "message_delta":
                stop_reason = chunk["delta"].get("stop_reason") or stop_reason
                counts = chunk.get("usage") or {}
                if counts:
                    counters.update(counts)
                    usage = _usage(counters)
                    yield UsageEvent(usage=usage)
            case "message_stop":
                if pending_tools:
                    yield ErrorEvent(
                        message="Anthropic ended the stream before a tool block closed."
                    )
                else:
                    yield MessageDoneEvent(stop_reason=stop_reason)
                return
            case "error":
                yield stream_error(chunk, "Anthropic stream error.")
                return


def _usage(counts: dict[str, int]) -> TokenUsage:
    read = counts.get("cache_read_input_tokens", 0)
    created = counts.get("cache_creation_input_tokens", 0)
    return TokenUsage(
        input_tokens=counts.get("input_tokens", 0) + read + created,
        output_tokens=counts.get("output_tokens", 0),
        cache_read_input_tokens=read,
        cache_creation_input_tokens=created,
    )
