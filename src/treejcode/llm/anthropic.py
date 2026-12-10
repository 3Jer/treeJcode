"""Anthropic Messages API streaming and Extended Thinking."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx

from treejcode.llm._http import HTTPStreamingClient, _decode_object, _error_message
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
    ) -> AsyncGenerator[StreamEvent, None]:
        payload: dict[str, Any] = {
            "model": self.model_name,
            "max_tokens": self._config.max_tokens,
            "stream": True,
            "messages": [_serialize_message(message) for message in messages],
        }
        if system_prompt:
            payload["system"] = system_prompt
        if tools:
            payload["tools"] = list(tools)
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
    usage = TokenUsage()
    stop_reason: str | None = None

    async for frame in iter_sse_events(response):
        if frame.event == "ping":
            continue
        chunk = _decode_object(frame.data)
        match chunk.get("type", frame.event):
            case "message_start":
                counts = chunk["message"].get("usage") or {}
                usage = TokenUsage(
                    input_tokens=counts.get("input_tokens", 0),
                    output_tokens=counts.get("output_tokens", 0),
                )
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
                    pending_tools[index] = _PendingTool(
                        block["id"], block["name"], block.get("input", {})
                    )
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
                    params = _decode_object(raw) if raw.strip() else tool.initial_input
                    yield ToolUseEvent(id=tool.id, name=tool.name, input=params, block_index=index)
            case "message_delta":
                stop_reason = chunk["delta"].get("stop_reason") or stop_reason
                counts = chunk.get("usage") or {}
                if "output_tokens" in counts:
                    usage = TokenUsage(
                        input_tokens=usage.input_tokens,
                        output_tokens=counts["output_tokens"],
                    )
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
                yield ErrorEvent(message=_error_message(chunk, "Anthropic stream error."))
                return
