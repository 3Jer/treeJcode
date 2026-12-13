"""Scripted LLM client for deterministic offline tests."""

from __future__ import annotations

from collections import deque
from collections.abc import AsyncGenerator, Iterable, Sequence
from contextlib import aclosing
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from treejcode.llm.base import ErrorEvent, StreamEvent
from treejcode.session.models import Message

type Script = Iterable[StreamEvent] | AsyncGenerator[StreamEvent, None]


@dataclass(frozen=True)
class FakeRequest:
    system_prompt: str | None
    messages: tuple[Message, ...]
    tools: tuple[dict[str, Any], ...] | None = None
    max_tokens: int | None = None
    model: str | None = None


class FakeLLMClient:
    def __init__(
        self,
        responses: Iterable[Script] = (),
        *,
        provider_name: str = "fake",
        model_name: str = "fake-model",
        thinking_enabled: bool = False,
        thinking_budget: int = 0,
    ) -> None:
        self._responses = deque(responses)
        self.provider_name = provider_name
        self.model_name = model_name
        self.thinking_enabled = thinking_enabled
        self.thinking_budget = thinking_budget
        self.requests: list[FakeRequest] = []
        self.closed = False

    async def stream_chat(
        self,
        *,
        system_prompt: str | None,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        model: str | None = None,
    ) -> AsyncGenerator[StreamEvent, None]:
        if self.closed:
            yield ErrorEvent(message="The fake client is closed.")
            return
        self.requests.append(
            FakeRequest(
                system_prompt,
                tuple(message.model_copy(deep=True) for message in messages),
                deepcopy(tuple(tools)) if tools is not None else None,
                max_tokens,
                model,
            )
        )
        if not self._responses:
            yield ErrorEvent(message="No scripted response is available.")
            return

        response = self._responses.popleft()
        if isinstance(response, AsyncGenerator):
            async with aclosing(response):
                async for event in response:
                    yield event
        else:
            for event in response:
                yield event

    async def aclose(self) -> None:
        self.closed = True
