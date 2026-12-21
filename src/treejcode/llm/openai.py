"""OpenAI Chat Completions streaming, including compatible reasoning models."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Iterator, Sequence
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
    LLMError,
    MessageDoneEvent,
    StreamEvent,
    TextDeltaEvent,
    ThinkingDeltaEvent,
    ToolUseEvent,
    UsageEvent,
)
from treejcode.llm.sse import iter_sse_events
from treejcode.session.models import Message, TextBlock, TokenUsage, ToolResultBlock


class OpenAIClient(HTTPStreamingClient):
    @property
    def provider_name(self) -> str:
        return "openai"

    def stream_chat(
        self,
        *,
        system_prompt: str | None,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        model: str | None = None,
    ) -> AsyncGenerator[StreamEvent, None]:
        wire_messages: list[dict[str, Any]] = []
        if system_prompt:
            wire_messages.append({"role": "system", "content": system_prompt})
        for message in messages:
            wire_messages.extend(_wire_messages(message))
        payload: dict[str, Any] = {
            "model": model or self.model_name,
            "max_tokens": self.effective_max_tokens(max_tokens),
            "stream": True,
            "stream_options": {"include_usage": True},
            "messages": wire_messages,
        }
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool["name"],
                        "description": tool["description"],
                        "parameters": tool["input_schema"],
                    },
                }
                for tool in tools
            ]
        headers = {
            "content-type": "application/json",
            "authorization": f"Bearer {self._config.api_key}",
        }
        return self._stream_request("/chat/completions", headers, payload, _stream_events)


def _wire_messages(message: Message) -> Iterator[dict[str, Any]]:
    if message.role == "assistant":
        text = message.text_content()
        wire: dict[str, Any] = {"role": "assistant", "content": text}
        calls = message.tool_uses()
        if calls:
            wire["content"] = text or None
            wire["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": json.dumps(call.input, separators=(",", ":")),
                    },
                }
                for call in calls
            ]
        yield wire
        return

    results = [block for block in message.content if isinstance(block, ToolResultBlock)]
    for result in results:
        yield {"role": "tool", "tool_call_id": result.tool_use_id, "content": result.content}
    texts = [block.text for block in message.content if isinstance(block, TextBlock)]
    if not results or texts:
        yield {"role": "user", "content": "\n\n".join(texts)}


@dataclass
class _PendingTool:
    id: str | None = None
    name: str | None = None
    parts: list[str] = field(default_factory=list)

    def consume(self, chunk: dict[str, Any]) -> None:
        function = chunk.get("function") or {}
        if chunk.get("id") is not None:
            self.id = chunk["id"]
        if function.get("name") is not None:
            self.name = function["name"]
        if function.get("arguments") is not None:
            self.parts.append(function["arguments"])


def _tool_events(pending: dict[int, _PendingTool]) -> Iterator[ToolUseEvent]:
    for index in sorted(pending):
        tool = pending[index]
        raw = "".join(tool.parts)
        yield ToolUseEvent(
            id=tool.id,
            name=tool.name,
            input=_decode_tool_arguments(raw) if raw else {},
            block_index=2 + index,
        )
    pending.clear()


async def _stream_events(response: httpx.Response) -> AsyncGenerator[StreamEvent, None]:
    stop_reason: str | None = None
    received_chunk = False
    pending: dict[int, _PendingTool] = {}

    async for frame in iter_sse_events(response):
        if frame.event == "ping":
            continue
        if frame.data.strip() == "[DONE]":
            received_chunk = True
            break

        chunk = _decode_object(frame.data)
        if chunk.get("error") or frame.event == "error":
            yield stream_error(chunk, "OpenAI stream error.")
            return

        choices = chunk.get("choices")
        if choices is not None and not isinstance(choices, list):
            raise LLMError("Expected an array of choices.")
        if choices:
            choice = choices[0]
            delta = choice.get("delta") or {}
            if delta.get("reasoning_content"):
                yield ThinkingDeltaEvent(delta=delta["reasoning_content"], block_index=0)
            if delta.get("content"):
                yield TextDeltaEvent(delta=delta["content"], block_index=1)
            if stop_reason is None:
                for fragment in delta.get("tool_calls") or ():
                    index = fragment["index"]
                    if index not in pending:
                        pending[index] = _PendingTool()
                    pending[index].consume(fragment)
            finish_reason = choice.get("finish_reason")
            if finish_reason is not None:
                stop_reason = finish_reason
                for event in _tool_events(pending):
                    yield event

        usage = chunk.get("usage")
        if usage is not None:
            yield UsageEvent(
                usage=TokenUsage(
                    input_tokens=usage.get("prompt_tokens", 0),
                    cache_read_input_tokens=(usage.get("prompt_tokens_details") or {}).get(
                        "cached_tokens", 0
                    ),
                    output_tokens=usage.get("completion_tokens", 0),
                )
            )
        received_chunk = received_chunk or choices is not None or usage is not None

    if received_chunk:
        for event in _tool_events(pending):
            yield event
        yield MessageDoneEvent(stop_reason=stop_reason)
