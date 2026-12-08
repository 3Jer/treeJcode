"""Decode SSE frames from an HTTP response."""

import re
from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx

_LINE_ENDING = re.compile(rb"\r\n|\n|\r(?!\Z)")


@dataclass(frozen=True)
class SSEMessage:
    event: str | None
    data: str


async def iter_sse_events(response: httpx.Response) -> AsyncIterator[SSEMessage]:
    event: str | None = None
    data: list[str] = []
    async for line in _iter_lines(response):
        if not line:
            if data:
                yield SSEMessage(event, "\n".join(data))
            event = None
            data.clear()
            continue
        if line.startswith(":"):
            continue

        field, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if field == "event":
            event = value or None
        elif field == "data":
            data.append(value)

    if data:
        yield SSEMessage(event, "\n".join(data))


async def _iter_lines(response: httpx.Response) -> AsyncIterator[str]:
    pending = b""
    async for chunk in response.aiter_bytes():
        buffered = pending + chunk
        start = 0
        # A trailing CR may be the first half of a CRLF across chunks.
        for ending in _LINE_ENDING.finditer(buffered):
            yield buffered[start : ending.start()].decode("utf-8")
            start = ending.end()
        pending = buffered[start:]

    if pending:
        yield pending.removesuffix(b"\r").decode("utf-8")
