"""Shared HTTP and error handling for streaming providers."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing, suppress
from typing import Any

import httpx

from treejcode.config import LLMConfig
from treejcode.llm.base import ErrorEvent, LLMError, MessageDoneEvent, StreamEvent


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
                    with suppress(ValueError):
                        message = _error_message(response.json(), message)
                    terminal = ErrorEvent(message=message, status_code=response.status_code)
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


def _error_message(payload: object, fallback: str) -> str:
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = error.get("message")
            if isinstance(message, str) and message:
                return message
    return fallback
