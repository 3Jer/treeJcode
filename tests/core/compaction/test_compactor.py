import asyncio

import pytest

from treejcode.config import CompactionConfig
from treejcode.core._cancellation import Cancellation, RunCancelled
from treejcode.core.prompt import AssembledPrompt
from treejcode.llm.base import (
    ErrorEvent,
    MessageDoneEvent,
    TextDeltaEvent,
    ThinkingDeltaEvent,
    ToolUseEvent,
    UsageEvent,
)
from treejcode.llm.fake import FakeLLMClient
from treejcode.session.manager import ConversationManager
from treejcode.session.models import TextBlock, TokenUsage, ToolResultBlock, ToolUseBlock

LONG = ErrorEvent(message="too long", error_code="prompt_too_long")
DONE = MessageDoneEvent()
OK = [
    ThinkingDeltaEvent(delta="hidden"),
    TextDeltaEvent(delta="<summary>done</summary>", block_index=1),
    UsageEvent(usage=TokenUsage(input_tokens=8)),
    DONE,
]


def setup_history(tmp_path, responses, thinking=False, size=2500):
    from treejcode.core.compaction import ContextCompactor

    manager = ConversationManager()
    manager.begin_user_turn("original")
    manager.commit_assistant_turn([ToolUseBlock(name="ReadFile", id="a")])
    manager.add_tool_results([ToolResultBlock(tool_use_id="a", content="z" * size)])
    manager.commit_assistant_turn([TextBlock(text="response")])
    manager.begin_user_turn("current")
    client = FakeLLMClient(responses, thinking_enabled=thinking)
    compactor = ContextCompactor(
        client,
        manager,
        cwd=tmp_path,
        config=CompactionConfig(keep_recent_tokens=512),
        context_window_tokens=32000,
    )
    prompt = AssembledPrompt("system", manager.messages, ({"name": "example"},))
    return manager, client, compactor, prompt


@pytest.mark.parametrize("thinking", [True, False])
async def test_primary(tmp_path, thinking):
    manager, client, compact, prompt = setup_history(tmp_path, [OK], thinking)
    async with Cancellation(None) as cancel:
        result = await compact.compact(prompt, "auto", cancel)
    assert result.strategy == "llm_summary"
    request = client.requests[0]
    assert (
        request.system_prompt == "system"
        and request.tools == prompt.tools
        and request.max_tokens == 8000
    )
    assert len(request.messages) == len(prompt.messages)
    assert ("<analysis>" in request.messages[-1].text_content()) is not thinking
    assert manager.messages[-1].text_content() == prompt.messages[-1].text_content() == "current"
    assert (
        "done" in manager.messages[0].text_content()
        and "hidden" not in manager.messages[0].text_content()
    )
    assert manager.total_usage.input_tokens == 8


@pytest.mark.parametrize("bad", [[ToolUseEvent(id="b", name="oops"), DONE], [DONE], [LONG]])
async def test_plain_fallback(tmp_path, bad):
    manager, client, compact, prompt = setup_history(tmp_path, [bad, OK])
    async with Cancellation(None) as cancel:
        result = await compact.compact(prompt, "auto", cancel)
    assert result.strategy == "llm_summary" and len(client.requests) == 2
    fallback = client.requests[-1]
    assert fallback.tools is None and len(fallback.messages) == 1
    assert "[ToolResult a (ok)]" in fallback.messages[0].text_content()
    assert "current" not in fallback.messages[0].text_content()


async def test_progressive_trim(tmp_path):
    manager, client, compact, prompt = setup_history(tmp_path, [[LONG], [LONG], OK])
    async with Cancellation(None) as cancel:
        result = await compact.compact(prompt, "force", cancel)
    assert result.strategy == "llm_summary"
    first, second, third = [r.messages[0].text_content() for r in client.requests]
    assert "z" * 2500 in first and "2300 chars omitted" in second
    assert "Earliest 1 messages omitted" in third and "[ToolUse ReadFile" in third


async def test_circuit_and_force(tmp_path):
    manager, client, compact, prompt = setup_history(
        tmp_path, [[ErrorEvent(message="offline")]] * 4 + [OK]
    )
    async with Cancellation(None) as cancel:
        for _ in range(3):
            assert (await compact.compact(prompt, "auto", cancel)).status == "failed"
        assert compact.circuit_open
        assert (await compact.compact(prompt, "auto", cancel)).status == "skipped"
        result = await compact.compact(prompt, "force", cancel)
        assert (
            result.strategy == "deterministic_trim"
            and "original" in manager.messages[0].text_content()
        )
        await compact.compact(AssembledPrompt("system", manager.messages), "force", cancel)
        assert not compact.circuit_open and len(client.requests) == 5


async def test_cancel_while_falling_back(tmp_path):
    signal = asyncio.Event()
    closed = asyncio.Event()

    async def waiting():
        try:
            signal.set()
            yield TextDeltaEvent(delta="partial")
            await asyncio.Event().wait()
        finally:
            closed.set()

    manager, client, compact, prompt = setup_history(
        tmp_path, [[UsageEvent(usage=TokenUsage(input_tokens=4)), DONE], waiting()]
    )
    async with Cancellation(signal) as cancel:
        with pytest.raises(RunCancelled):
            await compact.compact(prompt, "auto", cancel)
    assert (
        closed.is_set()
        and manager.messages == prompt.messages
        and manager.total_usage == TokenUsage()
    )
    assert compact.consecutive_failures == 0


async def test_massive_final_pair(tmp_path):
    from treejcode.core.compaction.compactor import partition_atomic_groups

    manager, client, compact, prompt = setup_history(
        tmp_path, [[ErrorEvent(message="offline")]], size=200000
    )
    history = manager.replace_messages(prompt.messages[:3])
    assert partition_atomic_groups(history)[-1] == history[1:]
    async with Cancellation(None) as cancel:
        result = await compact.compact(AssembledPrompt("s", history), "force", cancel)
    assert result.tokens_after < 14280
    assert manager.messages[-2].tool_uses()[0].id == manager.messages[-1].content[0].tool_use_id
    assert "Truncated" in manager.messages[-1].content[0].content


async def test_repeat_recovery_keeps_original_request(tmp_path):
    manager, client, compact, prompt = setup_history(
        tmp_path, [OK, [ErrorEvent(message="offline")]]
    )
    async with Cancellation(None) as cancel:
        await compact.compact(prompt, "auto", cancel)
        result = await compact.compact(AssembledPrompt("s", manager.messages), "force", cancel)
    assert result.strategy == "deterministic_trim"
    assert "Original request: original" in manager.messages[0].text_content()
    assert manager.messages[0].text_content().count("<compaction-summary>") == 1


async def test_oversized_call_does_not_defeat_hard_limit(tmp_path):
    manager, client, compact, prompt = setup_history(tmp_path, [[ErrorEvent(message="offline")]])
    history = prompt.messages[:3]
    history[1].tool_uses()[0].input["data"] = "x" * 150000
    manager.replace_messages(history)
    async with Cancellation(None) as cancel:
        result = await compact.compact(AssembledPrompt("s", history), "force", cancel)
    assert result.tokens_after <= 14280
    assert manager.messages[0].text_content().endswith("not present here.")
    assert manager.messages[-1].role == "user"


async def test_plaintext_pretrim_excludes_oversize_and_recent(tmp_path):
    manager, client, compact, prompt = setup_history(tmp_path, [OK], size=300000)
    async with Cancellation(None) as cancel:
        await compact.compact(prompt, "auto", cancel)
    assert len(client.requests) == 1 and client.requests[0].tools is None
    text = client.requests[0].messages[0].text_content()
    assert "299800 chars omitted" in text and "current" not in text


async def test_single_huge_request_in_minimum_window(tmp_path):
    from treejcode.core.compaction import ContextCompactor

    manager = ConversationManager()
    manager.begin_user_turn("中" * 5000)
    compact = ContextCompactor(
        FakeLLMClient(),
        manager,
        cwd=tmp_path,
        config=CompactionConfig(),
        context_window_tokens=1000,
    )
    async with Cancellation(None) as cancel:
        result = await compact.compact(AssembledPrompt("s", manager.messages), "force", cancel)
    assert result.strategy == "deterministic_trim" and result.tokens_after <= 252
    assert "</compaction-summary>" in manager.messages[0].text_content()
    assert "messages omitted" in manager.messages[0].text_content()
