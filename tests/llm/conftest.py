import json

import httpx
import pytest

from treejcode.config import LLMConfig
from treejcode.llm.base import create_llm_client


@pytest.fixture
def tool_schema():
    return {
        "name": "ReadFile",
        "description": "Read a file",
        "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}},
    }


@pytest.fixture
def tool_chat():
    async def chat(provider, frames, *, messages=(), tools=None, system_prompt=None):
        requests = []
        body = "".join(
            f"data: {frame if isinstance(frame, str) else json.dumps(frame)}\n\n"
            for frame in frames
        )

        def handle(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=body)

        config = LLMConfig(
            provider=provider, base_url="https://example.test", api_key="synthetic-test-key"
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            client = create_llm_client(config, http_client=http)
            events = [
                event
                async for event in client.stream_chat(
                    system_prompt=system_prompt, messages=messages, tools=tools
                )
            ]
        assert len(requests) == 1
        return requests[0], events

    return chat
