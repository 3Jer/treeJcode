"""OpenAI Chat Completions streaming, including compatible reasoning models."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Sequence
from typing import Any

import httpx

from treejcode.llm._http import HTTPStreamingClient, _decode_object, _error_message
from treejcode.llm.base import (
    ErrorEvent,
    LLMError,
    MessageDoneEvent,
    StreamEvent,
    TextDeltaEvent,
    ThinkingDeltaEvent,
    UsageEvent,
)
from treejcode.llm.sse import iter_sse_events
from treejcode.session.models import Message, TokenUsage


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
    ) -> AsyncGenerator[StreamEvent, None]:
        wire_messages = []
        if system_prompt:
            wire_messages.append({"role": "system", "content": system_prompt})
        wire_messages.extend(
            {"role": message.role, "content": message.text_content()} for message in messages
        )
        payload = {
            "model": self.model_name,
            "max_tokens": self._config.max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
            "messages": wire_messages,
        }
        headers = {
            "content-type": "application/json",
            "authorization": f"Bearer {self._config.api_key}",
        }
        return self._stream_request("/chat/completions", headers, payload, _stream_events)


async def _stream_events(response: httpx.Response) -> AsyncGenerator[StreamEvent, None]:
    stop_reason: str | None = None
    received_chunk = False

    async for frame in iter_sse_events(response):
        if frame.event == "ping":
            continue
        if frame.data.strip() == "[DONE]":
            yield MessageDoneEvent(stop_reason=stop_reason)
            return

        chunk = _decode_object(frame.data)
        if chunk.get("error") or frame.event == "error":
            yield ErrorEvent(message=_error_message(chunk, "OpenAI stream error."))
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
            finish_reason = choice.get("finish_reason")
            if finish_reason is not None:
                stop_reason = finish_reason

        usage = chunk.get("usage")
        if usage is not None:
            yield UsageEvent(
                usage=TokenUsage(
                    input_tokens=usage.get("prompt_tokens", 0),
                    output_tokens=usage.get("completion_tokens", 0),
                )
            )
        received_chunk = received_chunk or choices is not None or usage is not None

    if received_chunk:
        yield MessageDoneEvent(stop_reason=stop_reason)
