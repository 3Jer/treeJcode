"""Shared HTTP and error handling for streaming providers."""

from __future__ import annotations

import json
import math
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing, suppress
from typing import Any

import httpx

from treejcode.config import LLMConfig
from treejcode.llm.base import ErrorCode, ErrorEvent, LLMError, MessageDoneEvent, StreamEvent


class HTTPStreamingClient:
    def __init__(self, config: LLMConfig, *, http_client: httpx.AsyncClient | None = None) -> None:
        self._config = config
        self._http = http_client
        if self._http is None:
            self._http = httpx.AsyncClient(
                timeout=httpx.Timeout(
                    connect=config.connect_timeout_seconds,
                    read=config.read_timeout_seconds,
                    write=config.write_timeout_seconds,
                    pool=config.pool_timeout_seconds,
                )
            )

    @property
    def model_name(self) -> str:
        return self._config.model

    @property
    def thinking_enabled(self) -> bool:
        return self._config.thinking_enabled

    @property
    def thinking_budget(self) -> int:
        return self._config.thinking_budget

    def effective_max_tokens(self, max_tokens: int | None) -> int:
        if max_tokens is None:
            return self._config.max_tokens
        if self._config.provider == "anthropic" and self.thinking_enabled:
            return max(max_tokens, self.thinking_budget + 1024)
        return max_tokens

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _stream_request(
        self,
        path: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        decode: Callable[[httpx.Response], AsyncGenerator[StreamEvent, None]],
    ) -> AsyncGenerator[StreamEvent, None]:
        base_url = self._config.base_url
        if not base_url.endswith("/v1"):
            base_url += "/v1"

        terminal: ErrorEvent | MessageDoneEvent
        try:
            async with self._http.stream(
                "POST", f"{base_url}{path}", headers=headers, json=payload
            ) as response:
                if response.is_success:
                    async with aclosing(decode(response)) as events:
                        async for event in events:
                            if isinstance(event, (ErrorEvent, MessageDoneEvent)):
                                terminal = event
                                break
                            yield event
                        else:
                            terminal = ErrorEvent(message="The response stream ended unexpectedly.")
                else:
                    await response.aread()
                    message = response.text.strip() or f"HTTP {response.status_code}"
                    body = None
                    with suppress(ValueError):
                        body = response.json()
                        message = _error_message(body, message)
                    terminal = ErrorEvent(
                        message=message,
                        status_code=response.status_code,
                        error_code=classify_error_code(message, response.status_code, payload=body),
                    )
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            # Protocol errors may include raw request header values.
            terminal = ErrorEvent(message=f"HTTP request failed ({type(exc).__name__}).")
        except (LLMError, KeyError, TypeError, ValueError, AttributeError):
            terminal = ErrorEvent(message="The provider returned a malformed stream event.")

        yield terminal


def _decode_object(data: str) -> dict[str, Any]:
    chunk = json.loads(data)
    if not isinstance(chunk, dict):
        raise LLMError("Expected a JSON object.")
    return chunk


def _finite_float(raw: str) -> float:
    # Non-finite numbers cannot round-trip through JSONL and the next HTTP request.
    number = float(raw)
    if not math.isfinite(number):
        raise ValueError("Non-finite tool argument")
    return number


def _decode_tool_arguments(raw: str) -> dict[str, Any]:
    """Decode tool call JSON arguments without aborting the stream on malformed payloads."""
    if not raw.strip():
        return {}
    try:
        parsed = json.loads(raw, parse_float=_finite_float, parse_constant=_finite_float)
    except json.JSONDecodeError as exc:
        return {
            "_raw": raw,
            "_parse_error": f"Tool arguments must be a valid JSON object ({exc.msg}).",
        }
    except (ValueError, RecursionError):
        # Numbers or nesting beyond the decoder's limits.
        parsed = None
    if isinstance(parsed, dict):
        return parsed
    return {"_raw": raw, "_parse_error": "Tool arguments must be a valid JSON object."}


def _error_message(payload: object, fallback: str) -> str:
    if isinstance(payload, dict):
        error = payload.get("error", payload)
        if isinstance(error, dict):
            message = error.get("message")
            if isinstance(message, str) and message:
                return message
    return fallback


def classify_error_code(
    message: str, status_code: int | None, *, payload: object = None
) -> ErrorCode | None:
    if status_code not in (None, 400, 413):
        return None
    if isinstance(payload, dict):
        error = payload.get("error", payload)
        if isinstance(error, dict) and any(
            error.get(key) in ("context_length_exceeded", "prompt_too_long", "request_too_large")
            for key in ("type", "code")
        ):
            return "prompt_too_long"
    if any(
        term in message.lower()
        for term in (
            "prompt is too long",
            "context length exceeded",
            "maximum context length",
            "too many tokens",
            "exceeds the context window",
            "input is too long",
        )
    ):
        return "prompt_too_long"
    return None


def stream_error(chunk: dict[str, Any], fallback: str) -> ErrorEvent:
    message = _error_message(chunk, fallback)
    return ErrorEvent(message=message, error_code=classify_error_code(message, None, payload=chunk))
