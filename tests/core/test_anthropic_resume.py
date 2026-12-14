import asyncio
import json

import httpx

from treejcode.config import LLMConfig
from treejcode.core import AgentLoop
from treejcode.llm.base import create_llm_client
from treejcode.security.models import SecurityConfig
from treejcode.session.manager import ConversationManager
from treejcode.session.models import ThinkingBlock
from treejcode.tools import ToolContext, ToolRegistry


class _InterruptedThinking(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield (
            b'data: {"type":"content_block_delta","index":0,'
            b'"delta":{"type":"thinking_delta","thinking":"Interrupted thinking"}}\n\n'
        )
        await asyncio.Future()


async def test_anthropic_followup_serializes_interrupted_thinking_history(tmp_path):
    requests = []

    def handler(request):
        requests.append(json.loads(request.content)["messages"])
        if len(requests) == 1:
            return httpx.Response(200, stream=_InterruptedThinking())
        return httpx.Response(200, content=b'data: {"type":"message_stop"}\n\n')

    config = LLMConfig(base_url="https://example.test", thinking_enabled=True)
    client = create_llm_client(
        config, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    conversation = ConversationManager()
    agent = AgentLoop(
        client,
        conversation,
        ToolRegistry(),
        ToolContext(cwd=tmp_path),
        enable_skills=False,
        enable_subagents=False,
        security_config=SecurityConfig(sandbox_mode="off", global_config_dir=tmp_path / "global"),
    )
    cancel = asyncio.Event()
    try:
        async for event in agent.run("Think about this", cancel_event=cancel):
            if event.type == "thinking_delta":
                cancel.set()
        assert event.finish_reason == "cancelled"
        (thinking,) = conversation.messages[-1].content
        assert isinstance(thinking, ThinkingBlock)
        assert thinking.thinking == "Interrupted thinking"
        assert thinking.signature is None

        followup = [event async for event in agent.run("Follow up")]
        assert followup[-1].finish_reason == "completed"
    finally:
        await agent.aclose()
    assert requests[1] == [
        {"role": "user", "content": [{"type": "text", "text": "Think about this"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "[Response interrupted]"}]},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Follow up", "cache_control": {"type": "ephemeral"}}
            ],
        },
    ]
