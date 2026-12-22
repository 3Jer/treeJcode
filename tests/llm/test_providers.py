import asyncio
import json
from contextlib import aclosing

import httpx
import pytest

from treejcode.config import LLMConfig
from treejcode.session.models import Message, TextBlock, ThinkingBlock, TokenUsage


def _frame(chunk: dict, event: str | None = None) -> str:
    event_header = f"event: {event}\n" if event else ""
    return f"{event_header}data: {json.dumps(chunk)}\n\n"


async def _chat(config, handler, *, system_prompt=None, messages=(), **kwargs):
    from treejcode.llm.base import create_llm_client

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = create_llm_client(config, http_client=http_client)
    try:
        return [
            event
            async for event in client.stream_chat(
                system_prompt=system_prompt, messages=messages, **kwargs
            )
        ]
    finally:
        await client.aclose()
        assert http_client.is_closed


@pytest.mark.parametrize("base_url", ["https://example.test/", "https://example.test/v1/"])
async def test_anthropic_stream_and_signed_history_round_trip(base_url):
    from treejcode.llm.base import (
        MessageDoneEvent,
        TextDeltaEvent,
        ThinkingDeltaEvent,
        ThinkingSignatureEvent,
        UsageEvent,
    )

    frames = [
        ("message_start", {"message": {"usage": {"input_tokens": 12, "output_tokens": 1}}}),
        (
            "content_block_start",
            {"index": 0, "content_block": {"type": "thinking", "thinking": ""}},
        ),
        (
            "content_block_delta",
            {"index": 0, "delta": {"type": "thinking_delta", "thinking": "Plan"}},
        ),
        (
            "content_block_delta",
            {"index": 0, "delta": {"type": "signature_delta", "signature": "sig"}},
        ),
        ("content_block_stop", {"index": 0}),
        ("ping", {}),
        (
            "content_block_start",
            {"index": 1, "content_block": {"type": "text", "text": "Initial "}},
        ),
        ("content_block_delta", {"index": 1, "delta": {"type": "text_delta", "text": "answer"}}),
        ("content_block_stop", {"index": 1}),
        ("message_delta", {"delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 9}}),
        ("message_stop", {}),
    ]

    def handler(request):
        assert request.method == "POST"
        assert request.url == "https://example.test/v1/messages"
        assert request.headers["x-api-key"] == "synthetic-test-key"
        assert request.headers["anthropic-version"] == "2023-06-01"
        assert request.headers["content-type"] == "application/json"
        assert json.loads(request.content) == {
            "model": "claude-sonnet-4-6",
            "max_tokens": 16384,
            "stream": True,
            "system": [
                {
                    "type": "text",
                    "text": "System instructions",
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            "thinking": {"type": "enabled", "budget_tokens": 2048},
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "First question"}]},
                {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "Signed", "signature": "opaque"},
                        {"type": "thinking", "thinking": "Unsigned"},
                        {"type": "text", "text": "Previous answer"},
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "Next question",
                            "cache_control": {"type": "ephemeral"},
                        }
                    ],
                },
            ],
        }
        return httpx.Response(
            200, text="".join(_frame({"type": event, **chunk}, event) for event, chunk in frames)
        )

    events = await _chat(
        LLMConfig(base_url=base_url, api_key="synthetic-test-key", thinking_enabled=True),
        handler,
        system_prompt="System instructions",
        messages=[
            Message.user_text("First question"),
            Message(
                role="assistant",
                content=[
                    ThinkingBlock(thinking="Signed", signature="opaque"),
                    ThinkingBlock(thinking="Unsigned"),
                    TextBlock(text="Previous answer"),
                ],
            ),
            Message.user_text("Next question"),
        ],
    )

    assert events == [
        UsageEvent(usage=TokenUsage(input_tokens=12, output_tokens=1)),
        ThinkingDeltaEvent(delta="Plan", block_index=0),
        ThinkingSignatureEvent(signature="sig", block_index=0),
        TextDeltaEvent(delta="Initial ", block_index=1),
        TextDeltaEvent(delta="answer", block_index=1),
        UsageEvent(usage=TokenUsage(input_tokens=12, output_tokens=9)),
        MessageDoneEvent(stop_reason="end_turn"),
    ]


@pytest.mark.parametrize("done", [True, False])
@pytest.mark.parametrize("base_url", ["https://example.test/", "https://example.test/v1/"])
async def test_openai_stream_and_text_only_history(base_url, done):
    from treejcode.llm.base import MessageDoneEvent, TextDeltaEvent, ThinkingDeltaEvent, UsageEvent

    body = "".join(
        [
            _frame({"choices": [{"delta": {"role": "assistant"}, "finish_reason": None}]}),
            _frame({"choices": [{"delta": {"reasoning_content": "Plan", "content": None}}]}),
            _frame({"choices": [{"delta": {"content": "Answer"}, "finish_reason": None}]}),
            _frame({"choices": [{"delta": {}, "finish_reason": "stop"}]}),
            _frame({"choices": [], "usage": {"prompt_tokens": 15, "completion_tokens": 7}}),
        ]
    )
    if done:
        body += "data: [DONE]\n\ndata: invalid data after done\n\n"

    def handler(request):
        assert request.method == "POST"
        assert request.url == "https://example.test/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer synthetic-test-key"
        assert request.headers["content-type"] == "application/json"
        assert json.loads(request.content) == {
            "model": "gpt-4o",
            "max_tokens": 16384,
            "stream": True,
            "stream_options": {"include_usage": True},
            "messages": [
                {"role": "system", "content": "System instructions"},
                {"role": "user", "content": "First question"},
                {"role": "assistant", "content": "Previous answer"},
                {"role": "user", "content": "Next question"},
            ],
        }
        return httpx.Response(200, text=body)

    events = await _chat(
        LLMConfig(provider="openai", base_url=base_url, api_key="synthetic-test-key"),
        handler,
        system_prompt="System instructions",
        messages=[
            Message.user_text("First question"),
            Message(
                role="assistant",
                content=[
                    ThinkingBlock(thinking="Private reasoning"),
                    TextBlock(text="Previous answer"),
                ],
            ),
            Message.user_text("Next question"),
        ],
    )

    assert events == [
        ThinkingDeltaEvent(delta="Plan", block_index=0),
        TextDeltaEvent(delta="Answer", block_index=1),
        UsageEvent(usage=TokenUsage(input_tokens=15, output_tokens=7)),
        MessageDoneEvent(stop_reason="stop"),
    ]


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (401, b'{"error":{"type":"authentication_error","message":"Invalid key"}}', "Invalid key"),
        (429, b"Rate limited", "Rate limited"),
        (500, b'{"error":null}', '{"error":null}'),
    ],
)
async def test_http_errors_are_unified_events(provider, status, body, message):
    from treejcode.llm.base import ErrorEvent

    def handler(request):
        payload = json.loads(request.content)
        assert "system" not in payload
        assert "thinking" not in payload
        assert payload["messages"] == []
        return httpx.Response(status, content=body)

    assert await _chat(LLMConfig(provider=provider), handler, system_prompt="") == [
        ErrorEvent(message=message, status_code=status)
    ]


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
async def test_sse_error_terminates_without_sending_done(provider):
    from treejcode.llm.base import ErrorEvent

    body = _frame({"type": "error", "error": {"message": "Server unavailable"}}, "error")
    body += "data: [DONE]\n\n"
    assert await _chat(
        LLMConfig(provider=provider), lambda request: httpx.Response(200, text=body)
    ) == [ErrorEvent(message="Server unavailable")]


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
@pytest.mark.parametrize("body", ["data: {broken\n\n", ""])
async def test_malformed_and_empty_streams_emit_errors(provider, body):
    from treejcode.llm.base import ErrorEvent

    events = await _chat(
        LLMConfig(provider=provider), lambda request: httpx.Response(200, text=body)
    )

    assert len(events) == 1
    assert isinstance(events[0], ErrorEvent)
    assert events[0].message


async def test_anthropic_eof_after_text_is_an_incomplete_turn():
    from treejcode.llm.base import ErrorEvent, TextDeltaEvent

    body = _frame({"type": "content_block_start", "index": 0, "content_block": {"type": "text"}})
    body += _frame(
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "Partial"},
        }
    )
    events = await _chat(LLMConfig(), lambda request: httpx.Response(200, text=body))

    assert events[0] == TextDeltaEvent(delta="Partial")
    assert isinstance(events[1], ErrorEvent)


async def test_transport_timeout_is_reported_as_stream_error():
    from treejcode.llm.base import ErrorEvent

    def handler(request):
        raise httpx.ReadTimeout("read timed out", request=request)

    events = await _chat(LLMConfig(), handler)
    assert len(events) == 1
    assert isinstance(events[0], ErrorEvent)
    assert "ReadTimeout" in events[0].message


@pytest.mark.parametrize(
    ("provider", "first_frame"),
    [
        ("anthropic", _frame({"type": "message_start", "message": {"usage": {"input_tokens": 2}}})),
        ("openai", _frame({"choices": [], "usage": {"prompt_tokens": 2}})),
    ],
)
async def test_cancel_closes_pending_http_response(provider, first_frame):
    from treejcode.llm.base import UsageEvent, create_llm_client

    waiting = asyncio.Event()
    closed = asyncio.Event()
    received = []

    class PendingStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield first_frame.encode()
            waiting.set()
            await asyncio.Future()

        async def aclose(self):
            closed.set()

    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=PendingStream()))
    async with httpx.AsyncClient(transport=transport) as http_client:
        client = create_llm_client(LLMConfig(provider=provider), http_client=http_client)

        async def consume():
            async with aclosing(client.stream_chat(system_prompt=None, messages=[])) as stream:
                async for event in stream:
                    received.append(event)

        task = asyncio.create_task(consume())
        try:
            await asyncio.wait_for(waiting.wait(), timeout=2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=2)
            assert closed.is_set()
            assert received == [UsageEvent(usage=TokenUsage(input_tokens=2))]
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_transport_error_does_not_reveal_api_key_in_invalid_header():
    from treejcode.llm.base import ErrorEvent

    api_key = "synthetic-header-secret "

    def handler(request):
        key = request.headers["x-api-key"]
        raise httpx.LocalProtocolError(f"Illegal header value {key!r}", request=request)

    events = await _chat(LLMConfig(api_key=api_key), handler)

    assert len(events) == 1
    assert isinstance(events[0], ErrorEvent)
    assert "LocalProtocolError" in events[0].message
    assert api_key.strip() not in events[0].message


@pytest.mark.parametrize("invalid_choices", [None, False, {}])
async def test_openai_eof_without_a_valid_chunk_is_an_error(invalid_choices):
    from treejcode.llm.base import ErrorEvent

    events = await _chat(
        LLMConfig(provider="openai"),
        lambda request: httpx.Response(200, text=_frame({"choices": invalid_choices})),
    )

    assert len(events) == 1
    assert isinstance(events[0], ErrorEvent)


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
@pytest.mark.parametrize("status", [200, 400, 413])
async def test_context_error(provider, status):
    payload = {"type": "error", "error": {"code": "context_length_exceeded", "message": "limit"}}

    def handler(request):
        return httpx.Response(
            status, text=_frame(payload) if status == 200 else json.dumps(payload)
        )

    events = await _chat(LLMConfig(provider=provider), handler)
    assert events[-1].error_code == "prompt_too_long"


@pytest.mark.parametrize("caching", [True, False])
async def test_cache_and_thinking(caching):
    tool = {"name": "test"}

    def handler(request):
        data = json.loads(request.content)
        assert data["max_tokens"] == 3072 and data["thinking"]["budget_tokens"] == 2048
        assert ("cache_control" in data["tools"][0]) == caching
        assert isinstance(data["system"], list) == caching
        assert ["cache_control" in b for b in data["messages"][0]["content"]] == [
            caching,
            False,
            False,
        ]
        return httpx.Response(
            200,
            text=_frame(
                {
                    "type": "message_start",
                    "message": {
                        "usage": {
                            "input_tokens": 3,
                            "cache_read_input_tokens": 5,
                            "cache_creation_input_tokens": 7,
                        }
                    },
                }
            )
            + _frame(
                {
                    "type": "message_delta",
                    "delta": {},
                    "usage": {"output_tokens": 4, "cache_read_input_tokens": 6},
                }
            )
            + _frame({"type": "message_stop"}),
        )

    events = await _chat(
        LLMConfig(prompt_caching=caching, thinking_enabled=True),
        handler,
        system_prompt="s",
        tools=[tool],
        max_tokens=500,
        messages=[
            Message(
                role="assistant",
                content=[TextBlock(text="x"), TextBlock(text=""), ThinkingBlock(thinking="y")],
            )
        ],
    )
    assert tool == {"name": "test"}
    assert events[0].usage.input_tokens == 15
    assert events[1].usage == TokenUsage(
        input_tokens=16, output_tokens=4, cache_read_input_tokens=6, cache_creation_input_tokens=7
    )


async def test_openai_cache_breakdown():
    def handler(request):
        assert json.loads(request.content)["max_tokens"] == 8000
        return httpx.Response(
            200,
            text=_frame(
                {"usage": {"prompt_tokens": 10, "prompt_tokens_details": {"cached_tokens": 8}}}
            )
            + "data: [DONE]\n\n",
        )

    events = await _chat(LLMConfig(provider="openai"), handler, max_tokens=8000)
    assert events[0].usage == TokenUsage(input_tokens=10, cache_read_input_tokens=8)


async def test_fake_override():
    from treejcode.llm.fake import FakeLLMClient

    fake = FakeLLMClient(thinking_enabled=True, thinking_budget=900)
    await anext(fake.stream_chat(system_prompt=None, messages=[], max_tokens=8000))
    assert (
        fake.requests[0].max_tokens == 8000
        and fake.thinking_enabled
        and fake.thinking_budget == 900
    )


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
async def test_model_override(provider):
    from treejcode.llm.base import create_llm_client

    models = []

    def handle(request):
        models.append(json.loads(request.content)["model"])
        return httpx.Response(200, text="data: [DONE]\n\n")

    config = LLMConfig(provider=provider, api_key="test", model="normal")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        client = create_llm_client(config, http_client=http)
        for model in ("fork", None):
            async for _ in client.stream_chat(system_prompt=None, messages=[], model=model):
                pass
    assert models == ["fork", "normal"]
