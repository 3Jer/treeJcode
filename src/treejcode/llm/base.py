"""Provider-independent streaming protocol and client factory."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Any, Literal, Protocol

import httpx
from pydantic import BaseModel, Field

from treejcode.config import LLMConfig
from treejcode.session.models import Message, TokenUsage


class ThinkingDeltaEvent(BaseModel):
    type: Literal["thinking_delta"] = "thinking_delta"
    delta: str
    block_index: int = 0


class ThinkingSignatureEvent(BaseModel):
    type: Literal["thinking_signature"] = "thinking_signature"
    signature: str
    block_index: int = 0


class TextDeltaEvent(BaseModel):
    type: Literal["text_delta"] = "text_delta"
    delta: str
    block_index: int = 0


class UsageEvent(BaseModel):
    type: Literal["usage"] = "usage"
    usage: TokenUsage


class ToolUseEvent(BaseModel):
    type: Literal["tool_use"] = "tool_use"
    id: str
    name: str
    input: dict[str, Any] = Field(default_factory=dict)
    block_index: int = 0


class MessageDoneEvent(BaseModel):
    type: Literal["done"] = "done"
    stop_reason: str | None = None


type ErrorCode = Literal["prompt_too_long"]


class ErrorEvent(BaseModel):
    type: Literal["error"] = "error"
    message: str
    status_code: int | None = None
    error_code: ErrorCode | None = None


type StreamEvent = (
    ThinkingDeltaEvent
    | ThinkingSignatureEvent
    | TextDeltaEvent
    | ToolUseEvent
    | UsageEvent
    | MessageDoneEvent
    | ErrorEvent
)


class LLMError(RuntimeError):
    """A provider response could not be decoded."""


class LLMClient(Protocol):
    @property
    def provider_name(self) -> str: ...

    @property
    def model_name(self) -> str: ...

    @property
    def thinking_enabled(self) -> bool: ...

    def stream_chat(
        self,
        *,
        system_prompt: str | None,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        model: str | None = None,
    ) -> AsyncIterator[StreamEvent]: ...

    async def aclose(self) -> None: ...


def create_llm_client(
    config: LLMConfig, *, http_client: httpx.AsyncClient | None = None
) -> LLMClient:
    """Construct the selected provider, taking ownership of its HTTP client."""
    from treejcode.llm.anthropic import AnthropicClient
    from treejcode.llm.openai import OpenAIClient

    providers = {"anthropic": AnthropicClient, "openai": OpenAIClient}
    return providers[config.provider](config, http_client=http_client)
