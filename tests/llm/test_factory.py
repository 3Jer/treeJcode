import httpx
import pytest

from treejcode.config import LLMConfig


@pytest.mark.parametrize(
    ("provider", "model", "expected_client"),
    [
        ("anthropic", "claude-sonnet-4-6", "AnthropicClient"),
        ("openai", "gpt-4o", "OpenAIClient"),
    ],
)
async def test_factory_switches_provider(provider, model, expected_client):
    from treejcode.llm.anthropic import AnthropicClient
    from treejcode.llm.base import create_llm_client
    from treejcode.llm.openai import OpenAIClient

    classes = {"AnthropicClient": AnthropicClient, "OpenAIClient": OpenAIClient}
    client = create_llm_client(LLMConfig(provider=provider))
    try:
        assert isinstance(client, classes[expected_client])
        assert (client.provider_name, client.model_name) == (provider, model)
    finally:
        await client.aclose()


@pytest.mark.parametrize(
    ("override", "expected"),
    [
        ({}, {"connect": 10.0, "read": 120.0, "write": 30.0, "pool": 10.0}),
        (
            {
                "connect_timeout_seconds": 2,
                "read_timeout_seconds": 80,
                "write_timeout_seconds": 6,
                "pool_timeout_seconds": 3,
            },
            {"connect": 2.0, "read": 80.0, "write": 6.0, "pool": 3.0},
        ),
    ],
)
async def test_default_http_client_receives_fine_grained_timeouts(monkeypatch, override, expected):
    from treejcode.llm.base import MessageDoneEvent, create_llm_client

    def handle(request):
        assert request.extensions["timeout"] == expected
        return httpx.Response(200, text="data: [DONE]\n\n")

    transport = httpx.MockTransport(handle)

    async def mock_request(self, request):
        return await transport.handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", mock_request)
    client = create_llm_client(LLMConfig(provider="openai", **override))
    try:
        events = [event async for event in client.stream_chat(system_prompt=None, messages=[])]
        assert events == [MessageDoneEvent()]
    finally:
        await client.aclose()
