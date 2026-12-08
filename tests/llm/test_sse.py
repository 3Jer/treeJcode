import httpx


class _Chunks(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b": comment\r\n\r\neve"
        yield b"nt: ping\r\ndata: {}\r\n\r"
        yield b"\nevent: message\r\ndata: \xe4"
        yield b"\xbd\xa0\r\ndata:  second\r\n: keepalive\r\n\r\n"
        yield b"id: ignored\n\ndata: trailing"


async def test_sse_assembles_lines_and_flushes_trailing_event():
    from treejcode.llm.sse import iter_sse_events

    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200, headers={"Content-Type": "text/event-stream"}, stream=_Chunks()
        )
    )
    async with (
        httpx.AsyncClient(transport=transport) as client,
        client.stream("GET", "https://example.test/stream") as response,
    ):
        messages = [message async for message in iter_sse_events(response)]

    assert [(message.event, message.data) for message in messages] == [
        ("ping", "{}"),
        ("message", "你\n second"),
        (None, "trailing"),
    ]


async def test_sse_ignores_empty_frames_and_preserves_empty_data_fields():
    from treejcode.llm.sse import iter_sse_events

    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, content=b"\n: keepalive\n\ndata\ndata:x\n\n")
    )
    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.get("https://example.test/stream")
        messages = [message async for message in iter_sse_events(response)]

    assert [(message.event, message.data) for message in messages] == [(None, "\nx")]


async def test_unicode_separators_remain_inside_sse_data():
    from treejcode.llm.sse import iter_sse_events

    body = 'event: message\ndata: {"text":"before\u2028after\u2029end"}\n\n'
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, content=body.encode("utf-8"))
    )
    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.get("https://example.test/stream")
        messages = [message async for message in iter_sse_events(response)]

    assert [(message.event, message.data) for message in messages] == [
        ("message", '{"text":"before\u2028after\u2029end"}')
    ]
