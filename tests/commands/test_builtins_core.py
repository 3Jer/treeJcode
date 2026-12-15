import asyncio

import pytest

from treejcode import commands
from treejcode.config import CompactionConfig, SecurityConfig
from treejcode.core import AgentLoop
from treejcode.llm.base import ErrorEvent, MessageDoneEvent, TextDeltaEvent
from treejcode.llm.fake import FakeLLMClient
from treejcode.session.manager import ConversationManager
from treejcode.session.models import Message, TokenUsage
from treejcode.tools import ToolContext, ToolRegistry


def test_defaults_are_independent():
    first = commands.create_default_registry()
    second = commands.create_default_registry()
    first.unregister("help")
    assert not first.find("?") and second.find("?").name == "help"
    assert len(second.list_commands(include_hidden=True)) == 14
    assert second.find("c").cancellable and second.find("skills").type == "local"
    assert second.find("review") is None


async def test_help(dispatch, ui, client):
    assert await dispatch("/") == await dispatch("/help")
    assert "/session" in await dispatch("/? session")
    details = await dispatch("/h /c")
    assert all(s in details for s in ("/compact", "/c", "local", "focus", "压缩"))
    assert await dispatch("/help /nonexistent") == "未知命令: /nonexistent。输入 /help 查看可用命令"
    assert ui.notices[-1][1] == "warning" and not client.requests


async def test_status(dispatch, client, persisted, tmp_path):
    persisted.conversation.record_usage(TokenUsage(input_tokens=42, output_tokens=9))
    text = await dispatch("/status", target=persisted)
    for part in (
        "default",
        "Sandbox configured: off",
        "effective: off",
        "bwrap",
        "seccomp",
        "network",
        "fake / fake-model",
        "42 in",
        "9 out",
        "51",
        "0%",
        "Tools",
        "Messages",
        "Memory",
        str(tmp_path),
        persisted.session_id,
        "persisted",
    ):
        assert part in text
    assert "ephemeral" in await dispatch("/status")
    assert not client.requests


async def test_compaction_outcomes_and_focus(dispatch, ui, tmp_path):
    client = FakeLLMClient(
        [
            [ErrorEvent(message="offline error")],
            [TextDeltaEvent(delta="<summary>done</summary>"), MessageDoneEvent()],
        ]
    )
    agent = AgentLoop(
        client,
        ConversationManager(),
        ToolRegistry(),
        ToolContext(tmp_path),
        security_config=SecurityConfig(global_config_dir=tmp_path / "global"),
        compaction_config=CompactionConfig(keep_recent_tokens=512),
    )
    assert "无需压缩" in await dispatch("/compact", target=agent)
    assert not client.requests
    agent.conversation.restore_messages(
        [Message.user_text("x" * 4000), Message.assistant_text("ok")]
    )
    assert "上下文压缩失败: offline error" in await dispatch("/c", target=agent)
    assert ui.notices[-1][1] == "warning"
    assert "Context compacted (manual/llm_summary)" in await dispatch(
        "/compact 保留数据库", target=agent
    )
    assert "保留数据库" in client.requests[-1].messages[-1].text_content()
    signal = asyncio.Event()
    signal.set()
    with pytest.raises(asyncio.CancelledError):
        await dispatch("/compact", target=agent, cancel_event=signal)
    assert ui.actions == ["refresh"] * 4


@pytest.mark.parametrize("command", ["/clear", "/session new"])
async def test_empty_session(command, dispatch, persisted, ui, client):
    old = persisted.session_id
    persisted.conversation.begin_user_turn("previous")
    notice = await dispatch(command, target=persisted)
    assert persisted.session_id != old and persisted.session_id in notice
    assert not persisted.conversation.messages and not client.requests
    assert ui.actions == ["clear", "refresh"]
    assert (await persisted.get_status_snapshot()).session_path.is_file()
