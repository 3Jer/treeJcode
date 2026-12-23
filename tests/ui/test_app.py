import asyncio
from pathlib import Path

import pytest

from treejcode.config import AgentConfig
from treejcode.core import AgentLoop
from treejcode.llm.base import (
    ErrorEvent,
    MessageDoneEvent,
    TextDeltaEvent,
    ThinkingDeltaEvent,
    ThinkingSignatureEvent,
    ToolUseEvent,
    UsageEvent,
)
from treejcode.llm.fake import FakeLLMClient
from treejcode.security.models import SecurityConfig
from treejcode.session.manager import ConversationManager
from treejcode.session.models import Message, TokenUsage, ToolResultBlock, ToolUseBlock
from treejcode.tools import BaseTool, ToolContext, ToolRegistry, ToolResult


def _agent(client, tmp_path, *, conversation=None, prompt=None, registry=None, **options):
    options.setdefault(
        "security_config", SecurityConfig(sandbox_mode="off", global_config_dir=tmp_path / "global")
    )
    return AgentLoop(
        client,
        conversation or ConversationManager(),
        registry or ToolRegistry(),
        ToolContext(cwd=tmp_path),
        base_system_prompt=prompt,
        **options,
    )


async def _send(pilot, text):
    from treejcode.ui.widgets import ChatInput

    pilot.app.query_one(ChatInput).load_text(text)
    await pilot.press("enter")


def _status(pilot):
    from treejcode.ui.widgets import StatusBar

    return str(pilot.app.query_one(StatusBar).content)


def _transcript(pilot):
    from treejcode.ui.widgets import MessageView

    return "\n".join(str(view.content) for view in pilot.app.query(MessageView))


async def test_live_thinking_then_reply_and_multiturn_history(tmp_path):
    from treejcode.ui.app import TreeJCodeApp

    thinking_visible = asyncio.Event()
    finish_thinking = asyncio.Event()
    text_visible = asyncio.Event()
    finish_reply = asyncio.Event()

    async def reply():
        yield UsageEvent(usage=TokenUsage(input_tokens=5))
        yield ThinkingDeltaEvent(delta="Considering options", block_index=0)
        yield ThinkingSignatureEvent(signature="signed", block_index=0)
        thinking_visible.set()
        await finish_thinking.wait()
        yield TextDeltaEvent(delta="First answer [literal]", block_index=1)
        text_visible.set()
        await finish_reply.wait()
        yield UsageEvent(usage=TokenUsage(input_tokens=5, output_tokens=4))
        yield MessageDoneEvent(stop_reason="end_turn")

    client = FakeLLMClient(
        [reply(), [TextDeltaEvent(delta="Follow-up answer"), MessageDoneEvent()]],
        provider_name="anthropic",
        model_name="test-model",
    )
    conversation = ConversationManager()
    app = TreeJCodeApp(_agent(client, tmp_path, conversation=conversation, prompt="System prompt"))

    async with app.run_test() as pilot:
        assert "anthropic / test-model" in _status(pilot)
        assert "State: Idle" in _status(pilot)
        await _send(pilot, "First question")
        await asyncio.wait_for(thinking_visible.wait(), timeout=2)
        assert "First question" in _transcript(pilot)
        assert "Thinking" in _transcript(pilot)
        assert "Considering options" in _transcript(pilot)
        assert "State: Thinking..." in _status(pilot)
        assert conversation.messages == (Message.user_text("First question"),)

        finish_thinking.set()
        await asyncio.wait_for(text_visible.wait(), timeout=2)
        assert "First answer [literal]" in _transcript(pilot)
        assert "State: Streaming..." in _status(pilot)
        assert len(conversation.messages) == 1

        finish_reply.set()
        await pilot.pause()
        assert "Tokens: 5 in / 4 out (Total: 9)" in _status(pilot)
        assert "State: Idle" in _status(pilot)
        await _send(pilot, "Follow-up question")
        await pilot.pause()
        assert "Follow-up answer" in _transcript(pilot)
        assert "Tokens: 5 in / 4 out (Total: 9)" in _status(pilot)
        assert [message.role for message in client.requests[1].messages] == [
            "user",
            "assistant",
            "user",
        ]
        assert client.requests[1].messages[0].content[-1].text == "First question"
        assert client.requests[1].messages[1].text_content() == "First answer [literal]"
        assert client.requests[1].messages[1].content[0].signature == "signed"
        assert client.requests[1].messages[2].text_content() == "Follow-up question"
        assert client.requests[1].system_prompt.startswith("System prompt\n\n## Environment")
    assert client.closed


@pytest.mark.parametrize("key", ["shift+enter", "ctrl+j"])
async def test_newline_key_inserts_at_cursor_and_only_enter_submits(tmp_path, key):
    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import ChatInput

    client = FakeLLMClient([[TextDeltaEvent(delta="Answer"), MessageDoneEvent()]])
    async with TreeJCodeApp(_agent(client, tmp_path)).run_test() as pilot:
        area = pilot.app.query_one(ChatInput)
        await pilot.press("space", "enter")
        assert client.requests == []

        area.clear()
        await pilot.press("a", key, "b")
        assert area.text == "a\nb"
        assert client.requests == []

        await pilot.press("enter")
        await pilot.pause()
        assert client.requests[0].messages[0].content[-1].text == "a\nb"
        assert area.text == ""


@pytest.mark.parametrize("partial", [False, True])
async def test_escape_cancels_stream_keeps_app_open_and_allows_next_turn(tmp_path, partial):
    from treejcode.ui.app import TreeJCodeApp

    waiting = asyncio.Event()
    closed = asyncio.Event()

    async def reply():
        try:
            yield UsageEvent(usage=TokenUsage(input_tokens=3, output_tokens=1))
            if partial:
                yield TextDeltaEvent(delta="Partial answer")
            waiting.set()
            await asyncio.Future()
        finally:
            closed.set()

    client = FakeLLMClient([reply(), [TextDeltaEvent(delta="New answer"), MessageDoneEvent()]])
    conversation = ConversationManager()
    async with TreeJCodeApp(
        _agent(
            client, tmp_path, conversation=conversation, enable_skills=False, enable_subagents=False
        )
    ).run_test() as pilot:
        await _send(pilot, "Interrupted question")
        await asyncio.wait_for(waiting.wait(), timeout=2)
        await _send(pilot, "Ignored during streaming")
        assert len(client.requests) == 1

        await pilot.press("escape")
        await asyncio.wait_for(closed.wait(), timeout=2)
        assert pilot.app.is_running
        assert not client.closed
        assert "[Cancelled]" in _transcript(pilot)
        assert "State: Idle" in _status(pilot)
        expected_history = (
            (Message.user_text("Interrupted question"), Message.assistant_text("Partial answer"))
            if partial
            else ()
        )
        assert conversation.messages == expected_history
        assert conversation.total_usage.total_tokens == (4 if partial else 0)

        await _send(pilot, "New question")
        await pilot.pause()
        assert "New answer" in _transcript(pilot)
        assert client.requests[1].messages == (*expected_history, Message.user_text("New question"))


async def test_idle_ctrl_c_exits_and_closes_client(tmp_path):
    from treejcode.ui.app import TreeJCodeApp

    client = FakeLLMClient()
    app = TreeJCodeApp(_agent(client, tmp_path))
    async with app.run_test() as pilot:
        await pilot.press("ctrl+c")
        assert client.closed
    assert not app.is_running


@pytest.mark.parametrize("quit_key", ["ctrl+c", "ctrl+q", None])
async def test_shutdown_cancels_stream_before_closing_client(tmp_path, quit_key):
    from treejcode.ui.app import TreeJCodeApp

    waiting = asyncio.Event()
    lifecycle = []

    async def reply():
        try:
            yield TextDeltaEvent(delta="Partial")
            waiting.set()
            await asyncio.Future()
        finally:
            lifecycle.append("stream closed")

    class RecordingClient(FakeLLMClient):
        async def aclose(self):
            lifecycle.append("client closed")
            await super().aclose()

    client = RecordingClient([reply()])
    conversation = ConversationManager()
    app = TreeJCodeApp(_agent(client, tmp_path, conversation=conversation))
    async with app.run_test() as pilot:
        await _send(pilot, "Question")
        await asyncio.wait_for(waiting.wait(), timeout=2)
        if quit_key:
            await pilot.press(quit_key)
            assert client.closed

    assert lifecycle == ["stream closed", "client closed"]
    assert conversation.messages[-1] == Message.assistant_text("Partial")
    assert not app.is_running


@pytest.mark.parametrize("partial", [False, True])
async def test_stream_error_returns_to_idle_with_valid_history(tmp_path, partial):
    from treejcode.ui.app import TreeJCodeApp

    events = [TextDeltaEvent(delta="Partial")] if partial else []
    events.append(ErrorEvent(message="Provider unavailable", status_code=429))
    client = FakeLLMClient([events, [TextDeltaEvent(delta="Retry answer"), MessageDoneEvent()]])
    conversation = ConversationManager()
    async with TreeJCodeApp(
        _agent(client, tmp_path, conversation=conversation)
    ).run_test() as pilot:
        await _send(pilot, "Question")
        await pilot.pause()
        assert "Provider unavailable" in _transcript(pilot)
        assert "429" in _transcript(pilot)
        assert "State: Idle" in _status(pilot)
        assert tuple(message.role for message in conversation.messages) == (
            ("user", "assistant") if partial else ()
        )
        await _send(pilot, "Retry")
        await pilot.pause()
        assert "Retry answer" in _transcript(pilot)


async def test_conversation_scrolls_to_latest_line_while_streaming(tmp_path):
    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import ConversationView

    visible = asyncio.Event()
    finish = asyncio.Event()

    async def reply():
        yield TextDeltaEvent(delta="Long answer\n" * 40 + "Latest line")
        visible.set()
        await finish.wait()
        yield MessageDoneEvent()

    async with TreeJCodeApp(_agent(FakeLLMClient([reply()]), tmp_path)).run_test(
        size=(60, 15)
    ) as pilot:
        await _send(pilot, "Question")
        await asyncio.wait_for(visible.wait(), timeout=2)
        await pilot.pause()
        view = pilot.app.query_one(ConversationView)
        assert view.max_scroll_y > 0
        assert view.scroll_y == view.max_scroll_y
        finish.set()


async def test_status_keeps_streaming_state_visible_in_an_80_column_terminal(tmp_path):
    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import StatusBar

    waiting = asyncio.Event()

    async def reply():
        yield UsageEvent(usage=TokenUsage(input_tokens=1200, output_tokens=420))
        yield TextDeltaEvent(delta="Partial")
        waiting.set()
        await asyncio.Future()

    client = FakeLLMClient([reply()], provider_name="anthropic", model_name="claude-sonnet-4-6")
    async with TreeJCodeApp(_agent(client, tmp_path)).run_test(size=(80, 24)) as pilot:
        await _send(pilot, "Question")
        await asyncio.wait_for(waiting.wait(), timeout=2)
        await pilot.pause()

        rendered = pilot.app.query_one(StatusBar).render_line(0).text
        assert "anthropic" in rendered
        assert "Tokens: 1200 in / 420 out (Total: 1620)" in rendered
        assert "State: Streaming..." in rendered


async def test_react_tool_views_stream_results_and_preview_without_truncating_history(tmp_path):
    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import ToolCallView

    started = asyncio.Event()
    release = asyncio.Event()
    output = "First line\n" + "long output " * 40 + "END OF FILE"

    async def read(params, ctx):
        if Path(params["path"]).name == "failed.txt":
            return ToolResult(content="File not found", is_error=True)
        started.set()
        await release.wait()
        return ToolResult(content=output)

    registry = ToolRegistry()
    registry.register(BaseTool("ReadFile", "", {}, "read", read))
    client = FakeLLMClient(
        [
            [
                TextDeltaEvent(delta="I will read the files."),
                ToolUseEvent(id="ok", name="ReadFile", input={"path": "main.py"}, block_index=1),
                ToolUseEvent(
                    id="error", name="ReadFile", input={"path": "failed.txt"}, block_index=2
                ),
                UsageEvent(usage=TokenUsage(input_tokens=5, output_tokens=2)),
                MessageDoneEvent(stop_reason="tool_use"),
            ],
            [
                TextDeltaEvent(delta="Finished reading."),
                UsageEvent(usage=TokenUsage(input_tokens=8, output_tokens=3)),
                MessageDoneEvent(),
            ],
        ]
    )
    app = TreeJCodeApp(_agent(client, tmp_path, registry=registry))
    async with app.run_test(size=(105, 25)) as pilot:
        await _send(pilot, "Read")
        await asyncio.wait_for(started.wait(), 2)
        async with asyncio.timeout(2):
            while not str(list(app.query(ToolCallView))[1].content).startswith("✗"):
                await pilot.pause()

        first, second = app.query(ToolCallView)
        assert '⚙ ReadFile(path="main.py")' in str(first.content)
        assert '✗ ReadFile(path="failed.txt")' in str(second.content)
        assert "File not found" in str(second.content)
        assert "Running tools (Turn 1/150)..." in _status(pilot)
        release.set()
        await pilot.pause()
        assert '✓ ReadFile(path="main.py")' in str(first.content)
        assert "ms)" in str(first.content)
        assert "First line long output" in str(first.content)
        assert "END OF FILE" not in str(first.content)
        assert str(first.content).endswith("…")
        assert "Finished reading." in _transcript(pilot)
        assert "Tokens: 13 in / 5 out (Total: 18)" in _status(pilot)
        assert "State: Idle" in _status(pilot)
    assert client.requests[1].messages[-1].content[0].content == output


async def test_shift_tab_toggles_mode_only_while_idle(tmp_path):
    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import ChatInput

    waiting = asyncio.Event()

    async def reply():
        waiting.set()
        await asyncio.Future()
        yield MessageDoneEvent()

    client = FakeLLMClient([reply(), [TextDeltaEvent(delta="Answer"), MessageDoneEvent()]])
    app = TreeJCodeApp(_agent(client, tmp_path))
    async with app.run_test() as pilot:
        assert "Mode: Default" in _status(pilot)
        await pilot.press("shift+tab")
        assert "Mode: AcceptEdits" in _status(pilot)
        await pilot.press("shift+tab")
        assert "Mode: Plan" in _status(pilot)
        assert app.agent.mode == "plan"
        await _send(pilot, "Plan")
        await asyncio.wait_for(waiting.wait(), 2)
        await pilot.press("shift+tab")
        assert app.agent.mode == "plan"
        assert "<system-reminder>\nPlan Mode is active" in (
            client.requests[0].messages[-1].content[-1].text
        )
        assert app.query_one(ChatInput).read_only
        await pilot.press("escape")
        await pilot.pause()
        assert not app.query_one(ChatInput).read_only
        await pilot.press("shift+tab")
        assert "Mode: Default" in _status(pilot)
        assert app.agent.mode == "default"
        await _send(pilot, "Follow up")
        await pilot.pause()
        assert client.requests[0].system_prompt == client.requests[1].system_prompt
        assert client.requests[1].messages[-1].content[-1].text == "Follow up"
        assert "Plan Mode is active" not in client.requests[1].messages[-1].text_content()


async def test_escape_interrupts_tool_and_allows_a_followup(tmp_path):
    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import ChatInput, ToolCallView

    started = asyncio.Event()
    stopped = asyncio.Event()

    async def slow(params, ctx):
        try:
            started.set()
            await asyncio.Future()
        finally:
            stopped.set()

    registry = ToolRegistry()
    registry.register(BaseTool("Slow", "", {}, "command", slow))
    client = FakeLLMClient(
        [
            [ToolUseEvent(id="slow", name="Slow"), MessageDoneEvent()],
            [TextDeltaEvent(delta="Still here"), MessageDoneEvent()],
        ]
    )
    app = TreeJCodeApp(
        _agent(client, tmp_path, registry=registry, config=AgentConfig(mode="bypassPermissions"))
    )
    async with app.run_test() as pilot:
        await _send(pilot, "Run slow tool")
        await asyncio.wait_for(started.wait(), 2)
        await pilot.press("escape")
        await asyncio.wait_for(stopped.wait(), 2)
        await pilot.pause()
        assert "[Cancelled]" in _transcript(pilot)
        assert str(app.query_one(ToolCallView).content).startswith("✗ Slow")
        assert not app.query_one(ChatInput).read_only
        assert "State: Idle" in _status(pilot)
        assert app.is_running and not client.closed
        await _send(pilot, "Continue")
        await pilot.pause()
        assert "Still here" in _transcript(pilot)


async def test_initial_transcript_displays_tool_history(tmp_path):
    from treejcode.ui.app import TreeJCodeApp

    conversation = ConversationManager()
    conversation.begin_user_turn("Read")
    conversation.commit_assistant_turn(
        [ToolUseBlock(id="old", name="ReadFile", input={"path": "old.txt"})]
    )
    conversation.add_tool_results([ToolResultBlock(tool_use_id="old", content="Past result")])
    conversation.commit_assistant_turn([Message.assistant_text("Past answer").content[0]])
    app = TreeJCodeApp(_agent(FakeLLMClient(), tmp_path, conversation=conversation))
    async with app.run_test() as pilot:
        transcript = _transcript(pilot)
        assert 'ReadFile(path="old.txt")' in transcript
        assert "Past result" in transcript
        assert "Past answer" in transcript


@pytest.mark.parametrize("choice", ["y", "n", "a", "escape"])
async def test_permission_prompt_resolves_choice_and_restores_input(tmp_path, choice):
    import json

    from treejcode.tools import setup_default_tools
    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import ChatInput, PermissionPromptView

    def write(call_id, content):
        return [
            ToolUseEvent(
                id=call_id, name="WriteFile", input={"path": "note.txt", "content": content}
            ),
            MessageDoneEvent(stop_reason="tool_use"),
        ]

    reply = [TextDeltaEvent(delta="Done"), MessageDoneEvent()]
    client = FakeLLMClient([write("first", "first"), reply, write("second", "second"), reply])
    app = TreeJCodeApp(
        _agent(
            client,
            tmp_path,
            registry=setup_default_tools(ToolRegistry()),
            interactive_permissions=True,
        )
    )
    async with app.run_test(size=(90, 30)) as pilot:
        await _send(pilot, "Write the note")
        await pilot.pause()
        prompt = app.query_one(PermissionPromptView)
        panel = str(prompt.query_one("#permission-details").content)
        assert "WriteFile" in panel and "note.txt" in panel and "mode" in panel
        assert "(y) Allow once" in panel and "(n) Deny" in panel
        assert "(a) Always allow [WriteFile(note.txt)]" in panel
        assert "Waiting for approval..." in _status(pilot)
        assert app.query_one(ChatInput).read_only and prompt.has_focus
        await pilot.press(choice)
        await pilot.pause()
        assert not app.query(PermissionPromptView)
        assert not app.query_one(ChatInput).read_only and app.query_one(ChatInput).has_focus
        assert "State: Idle" in _status(pilot)
        target = tmp_path / "note.txt"
        rule_file = tmp_path / ".treejcode/permissions.local.json"
        if choice in ("y", "a"):
            assert target.read_text() == "first"
        else:
            assert not target.exists()
        if choice == "escape":
            assert "[Cancelled]" in _transcript(pilot)
        if choice == "n":
            result = client.requests[1].messages[-1].content[0]
            assert result.is_error and "denied by user" in result.content
        if choice == "a":
            assert json.loads(rule_file.read_text())["rules"][0]["rule"] == "WriteFile(note.txt)"
            await _send(pilot, "Write it again")
            await pilot.pause()
            assert not app.query(PermissionPromptView)
            assert target.read_text() == "second"
        else:
            assert not rule_file.exists()


async def test_sandbox_commands_report_and_switch_without_sending_a_model_request(
    tmp_path, monkeypatch
):
    from treejcode.security.os_sandbox import OsSandbox
    from treejcode.ui.app import TreeJCodeApp

    client = FakeLLMClient([])
    calls = []

    async def probe(argv):
        calls.append(argv)
        return len(calls) in (2, 3)

    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/bwrap" if name == "bwrap" else None)
    security = SecurityConfig(global_config_dir=tmp_path / "global")
    app = TreeJCodeApp(
        _agent(
            client,
            tmp_path,
            security_config=security,
            sandbox=OsSandbox(security, probe_runner=probe),
        )
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        assert "Sandbox: Off" in _status(pilot)
        assert _transcript(pilot).count("fell back to standard permission mode") == 1
        await _send(pilot, "/sandbox")
        assert "configured: auto_allow" in _transcript(pilot)
        assert "effective: off" in _transcript(pilot)
        await _send(pilot, "/sandbox auto")
        assert "Sandbox: Auto" in _status(pilot)
        await _send(pilot, "/sandbox on")
        assert "Sandbox: On" in _status(pilot)
        await _send(pilot, "/sandbox auto")
        assert "Sandbox: On" in _status(pilot)
        assert "bubblewrap sandbox unavailable" in _transcript(pilot)
        await _send(pilot, "/sandbox off")
        assert "Sandbox: Off" in _status(pilot)
        await _send(pilot, "/sandbox unknown")
        assert "/sandbox [auto|on|off|status]" in _transcript(pilot)
        await _send(pilot, "/sandbox status")
        assert "configured: off" in _transcript(pilot)
        assert _transcript(pilot).count("fell back to standard permission mode") == 1
        assert client.requests == []


async def test_mcp_startup_shows_dim_failure_and_keeps_healthy_tools(tmp_path, local_mcp_server):
    from treejcode.mcp.manager import MCPManager
    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import MessageView

    client = FakeLLMClient([[TextDeltaEvent(delta="Ready"), MessageDoneEvent()]])
    security = SecurityConfig(sandbox_mode="off", global_config_dir=tmp_path / "global")
    manager = MCPManager(tmp_path, security)
    try:
        app = TreeJCodeApp(_agent(client, tmp_path, mcp_manager=manager, security_config=security))
        async with app.run_test() as pilot:
            (notice,) = app.query(MessageView)
            assert "MCP server 'remote' failed to connect: Streamable HTTP" in str(notice.content)
            assert any(span.style == "dim" for span in notice.content.spans)
            assert "State: Idle" in _status(pilot)
            await _send(pilot, "Question")
            await pilot.pause()
            assert "Ready" in _transcript(pilot)
            assert [schema["name"] for schema in client.requests[0].tools] == [
                "LoadSkill",
                "Agent",
                "TaskOutput",
                "TeamCreate",
                "mcp__notes__lookup",
            ]
    finally:
        await manager.aclose()


@pytest.mark.parametrize("fails", [True, False])
async def test_context_meter_and_compaction_notices(tmp_path, fails):
    from treejcode.config import CompactionConfig
    from treejcode.ui.app import TreeJCodeApp

    done = MessageDoneEvent()
    summary = [ErrorEvent(message="offline")] if fails else [TextDeltaEvent(delta="summary"), done]
    client = FakeLLMClient(
        [
            [
                UsageEvent(usage=TokenUsage(input_tokens=168000)),
                TextDeltaEvent(delta="answer"),
                done,
            ],
            summary,
            [TextDeltaEvent(delta="ok"), done],
        ]
    )
    agent = _agent(
        client,
        tmp_path,
        compaction_config=CompactionConfig(max_consecutive_failures=1, keep_recent_tokens=512),
    )
    async with TreeJCodeApp(agent).run_test() as pilot:
        await _send(pilot, "q" * 2100)
        await pilot.pause()
        assert "Ctx: 84%" in _status(pilot)
        await _send(pilot, "next")
        await pilot.pause()
        assert "Compacting" in _transcript(pilot)
        if fails:
            assert "Compact paused" in _status(pilot) and "offline" in _transcript(pilot)
        else:
            assert "Context compacted (auto/llm_summary)" in _transcript(pilot)
            assert "Ctx: 84%" not in _status(pilot)


async def test_retry_replaces_partial_view(tmp_path):
    from treejcode.ui.app import TreeJCodeApp

    done = MessageDoneEvent()
    client = FakeLLMClient(
        [
            [
                TextDeltaEvent(delta="discard"),
                ErrorEvent(message="overflow", error_code="prompt_too_long"),
            ],
            [TextDeltaEvent(delta="handoff"), done],
            [TextDeltaEvent(delta="answer"), done],
        ]
    )
    async with TreeJCodeApp(_agent(client, tmp_path)).run_test() as pilot:
        await _send(pilot, "question")
        await pilot.pause()
        text = _transcript(pilot)
        assert "discard" not in text
        assert text.index("Context compacted") < text.index("answer")


async def test_session_ui(tmp_path):
    from treejcode.config import MemoryConfig, SessionConfig
    from treejcode.memory import MemoryCoordinator, MemoryStore
    from treejcode.session import SessionManager
    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import ChatInput, MessageView

    security = SecurityConfig(global_config_dir=tmp_path / "global", sandbox_mode="off")
    now = 100
    manager = SessionManager(tmp_path, security, SessionConfig(), clock=lambda: now)
    active = await manager.create_session()
    await active.append_message(Message.user_text("old question"))
    await active.append_message(
        Message.assistant_text("old answer"), usage=TokenUsage(input_tokens=20)
    )
    with active.path.open("a") as file:
        file.write("bad line\n")
    now += 90000000
    active, recovered = await manager.resume_session()
    client = FakeLLMClient(
        [
            [TextDeltaEvent(delta="new answer"), MessageDoneEvent()],
            [
                TextDeltaEvent(
                    delta='{"actions":[{"op":"upsert","filename":"one.md","name":"one",'
                    '"description":"new","type":"project","body":"entry"}]}'
                ),
                MessageDoneEvent(),
            ],
        ]
    )
    memory = MemoryCoordinator(client, MemoryStore(tmp_path, security, MemoryConfig()), manager)
    app = TreeJCodeApp(
        _agent(
            client,
            tmp_path,
            active_session=active,
            recovered_session=recovered,
            memory_coordinator=memory,
            context_window_tokens=20000,
        )
    )
    async with app.run_test() as pilot:
        text = _transcript(pilot)
        assert "old question" in text and "old answer" in text
        assert "hours ago" in text and "corrupted" in text
        assert "20 in" in _status(pilot) and "Ctx: 0%" not in _status(pilot)
        await _send(pilot, "new question")
        async with asyncio.timeout(3):
            while "Memory saved" not in _transcript(pilot):
                await pilot.pause()
        view = next(v for v in app.query(MessageView) if "Memory saved" in str(v.content))
        assert "one.md" in str(view.content) and view.content.spans[-1].style == "dim"
        assert app.focused is app.query_one(ChatInput)
        assert len(app.agent.conversation.messages) == 4
        assert "Memory saved" not in active.path.read_text()


async def test_slash_local_notices_and_runtime_transcript_sync(tmp_path):
    from treejcode.config import SessionConfig
    from treejcode.session import SessionManager
    from treejcode.ui.app import TreeJCodeApp

    manager = SessionManager(tmp_path, SecurityConfig(), SessionConfig())
    active = await manager.create_session()
    await active.append_message(Message.user_text("old question"))
    await active.append_message(Message.assistant_text("old answer"), TokenUsage(input_tokens=42))
    with active.path.open("a") as stream:
        stream.write("broken\n")
    before = active.path.read_bytes()
    client = FakeLLMClient()
    agent = _agent(client, tmp_path, session_manager=manager, active_session=active)
    async with TreeJCodeApp(agent).run_test() as pilot:
        for command in ("/", "/status", "/do", "/resume"):
            await _send(pilot, command)
        assert not client.requests and not agent.conversation.messages
        assert "可用命令" in _transcript(pilot) and "未知命令: /do" in _transcript(pilot)
        assert "用法：/resume" in _transcript(pilot)
        await _send(pilot, "/clear")
        assert "可用命令" not in _transcript(pilot) and "已清空" in _transcript(pilot)
        await _send(pilot, f"/session resume {active.session_id}")
        text = _transcript(pilot)
        assert "已清空" not in text and "old question" in text and "old answer" in text
        assert "corrupted" in text and "已恢复会话" in text and "42 in" in _status(pilot)
        await _send(pilot, "/resume invalid")
        assert "old answer" in _transcript(pilot)
        await _send(pilot, "/session new")
        assert "old answer" not in _transcript(pilot) and "0 in" in _status(pilot)
        assert not client.requests and active.path.read_bytes() == before


async def test_slash_prompt_handoff_and_path_passthrough(tmp_path):
    from treejcode.ui.app import TreeJCodeApp

    client = FakeLLMClient([[TextDeltaEvent(delta="review answer"), MessageDoneEvent()]] * 4)
    async with TreeJCodeApp(_agent(client, tmp_path)).run_test() as pilot:
        await _send(pilot, "/review 重点看并发")
        await pilot.pause()
        assert "review answer" in _transcript(pilot)
        prompt = client.requests[0].messages[-1].text_content()
        assert "git diff" in prompt and "补充关注点：重点看并发" in prompt
        await _send(pilot, "/plan 设计缓存方案")
        await pilot.pause()
        assert pilot.app.agent.mode == "plan" and "/plan 退出" in _status(pilot)
        assert pilot.app.agent.conversation.messages[-2] == Message.user_text("设计缓存方案")
        await _send(pilot, "/plan")
        for raw in ("/etc/hosts", "// comment"):
            await _send(pilot, raw)
            await pilot.pause()
            assert client.requests[-1].messages[-1].text_content() == raw
        assert len(client.requests) == 4


@pytest.mark.parametrize("action", ["escape", "close"])
async def test_slash_compact_cancellation_and_shutdown(tmp_path, action):
    from treejcode.config import CompactionConfig
    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import ChatInput

    started = asyncio.Event()
    closed = []

    async def pending():
        try:
            started.set()
            await asyncio.Future()
            yield MessageDoneEvent()
        finally:
            closed.append(not client.closed)

    client = FakeLLMClient([pending()])
    agent = _agent(client, tmp_path, compaction_config=CompactionConfig(keep_recent_tokens=512))
    before = agent.conversation.restore_messages(
        [Message.user_text("x" * 4000), Message.assistant_text("ok")]
    )
    async with TreeJCodeApp(agent).run_test() as pilot:
        area = pilot.app.query_one(ChatInput)
        await _send(pilot, "/c")
        await asyncio.wait_for(started.wait(), timeout=2)
        assert "Compacting..." in _status(pilot) and area.read_only
        await pilot.press("shift+tab", "tab", "a", "enter")
        assert agent.mode == "default" and not area.text
        if action == "escape":
            await pilot.press("escape")
            await pilot.pause()
            assert "[Compaction cancelled]" in _transcript(pilot)
            assert "State: Idle" in _status(pilot) and not area.read_only
            await _send(pilot, "/help")
            assert "可用命令" in _transcript(pilot)
    assert closed == [True] and client.closed and len(client.requests) == 1
    assert agent.conversation.messages == before and not agent.is_running


async def test_slash_completion_popup_and_normal_tabs(tmp_path):
    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import ChatInput, CommandSuggestions, StatusBar

    client = FakeLLMClient()
    async with TreeJCodeApp(_agent(client, tmp_path)).run_test(size=(60, 24)) as pilot:
        area = pilot.app.query_one(ChatInput)
        popup = pilot.app.query_one(CommandSuggestions)
        status = pilot.app.query_one(StatusBar)
        assert "/help" in status._status_text(58).plain and not popup.display
        area.load_text("/he")
        await pilot.press("tab")
        assert area.text == "/help " and area.cursor_location == (0, 6) and not popup.display
        area.load_text("/s")
        await pilot.press("tab")
        assert area.text == "/s" and popup.display
        assert all(s in str(popup.content) for s in ("/sandbox", "/session", "/status"))
        await pilot.press("escape")
        assert not popup.display and area.text == "/s"
        area.set_input_text("/s")
        await pilot.press("tab", "space")
        assert not popup.display
        for raw in ("plain", "/etc/hosts", "/h arg", "/x\ny", "//"):
            area.load_text(raw)
            area.move_cursor(area.document.end)
            await pilot.press("tab")
            assert area.text == raw + "\t" and not popup.display
        area.set_input_text("/")
        await pilot.press("tab")
        assert popup.display and "/compact (/c)" in str(popup.content)
        await pilot.press("enter")
        assert not popup.display and "可用命令" in _transcript(pilot)
        await pilot.press("shift+tab")
        assert pilot.app.agent.mode == "acceptEdits" and not client.requests


async def test_slash_custom_registry_lcp_and_deferred_work(tmp_path):
    from treejcode.commands import Command, CommandRegistry
    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import ChatInput, CommandSuggestions

    client = FakeLLMClient([[TextDeltaEvent(delta="custom answer"), MessageDoneEvent()]])
    registry = CommandRegistry()

    async def handle(ctx):
        ctx.ui.send_user_message("custom prompt")
        await asyncio.sleep(0)
        assert not client.requests
        ctx.ui.add_system_message("handler finished")

    for name in ("testing", "tester"):
        registry.register(Command(name, "custom", "prompt", handle, cancellable=True))
    app = TreeJCodeApp(_agent(client, tmp_path), command_registry=registry)
    async with app.run_test() as pilot:
        area = app.query_one(ChatInput)
        area.load_text("/t")
        await pilot.press("tab")
        assert area.text == "/test" and app.query_one(CommandSuggestions).display
        await _send(pilot, "/tester")
        await pilot.pause()
        text = _transcript(pilot)
        assert text.index("handler finished") < text.index("custom answer")
        assert client.requests[0].messages[-1].content[-1].text == "custom prompt"


@pytest.mark.parametrize("outcome", ["failed", "background_failed", "cancelled"])
async def test_unsuccessful_command_does_not_handoff_a_queued_prompt(tmp_path, outcome):
    from treejcode.commands import Command, CommandRegistry
    from treejcode.ui.app import TreeJCodeApp

    client = FakeLLMClient()
    registry = CommandRegistry()

    async def handle(ctx):
        ctx.ui.send_user_message("should not be sent")
        if outcome != "cancelled":
            raise RuntimeError("command failed")
        await ctx.cancel_event.wait()

    registry.register(
        Command("sample", "sample", "prompt", handle, cancellable=outcome != "failed")
    )
    agent = _agent(client, tmp_path)
    async with TreeJCodeApp(agent, command_registry=registry).run_test() as pilot:
        await _send(pilot, "/sample")
        if outcome == "cancelled":
            await pilot.press("escape")
        else:
            assert "command failed" in _transcript(pilot)
        await pilot.pause()
        assert not client.requests and not agent.conversation.messages
        assert "State: Idle" in _status(pilot)


async def test_narrow_status_preserves_plan_hint_and_compaction_state(tmp_path):
    from rich.cells import cell_len

    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import StatusBar

    async with TreeJCodeApp(_agent(FakeLLMClient(), tmp_path)).run_test(size=(44, 24)) as pilot:
        bar = pilot.app.query_one(StatusBar)
        bar.set_status(
            TokenUsage(),
            "Compacting...",
            mode="plan",
            context_tokens=900,
            context_window=1000,
            compaction_circuit_open=True,
        )
        text = bar._status_text(42).plain
        assert all(cell_len(line) <= 42 for line in text.splitlines())
        for label in (
            "Mode: Plan",
            "Sandbox: Off",
            "Ctx: 90%",
            "[Compact paused]",
            "/plan 退出",
            "State: Compacting...",
        ):
            assert label in text


async def test_resume_prompt_failure_keeps_transcript_in_sync(tmp_path):
    from treejcode.config import SessionConfig
    from treejcode.session import SessionManager
    from treejcode.ui.app import TreeJCodeApp

    class BrokenReminder:
        def get_reminders(self, context):
            raise RuntimeError("reminder unavailable")

    manager = SessionManager(tmp_path, SecurityConfig(), SessionConfig())
    saved = await manager.create_session()
    await saved.append_message(Message.user_text("saved question"))
    await saved.append_message(Message.assistant_text("saved answer"))
    agent = _agent(
        FakeLLMClient(), tmp_path, session_manager=manager, reminder_providers=[BrokenReminder()]
    )
    await agent.new_session()
    agent.conversation.restore_messages(
        [Message.user_text("other question"), Message.assistant_text("ok")]
    )
    async with TreeJCodeApp(agent).run_test() as pilot:
        await _send(pilot, f"/resume {saved.session_id}")
        text = _transcript(pilot)
        assert "reminder unavailable" in text
        assert agent.session_id == saved.session_id
        assert "saved question" in text and "other question" not in text
        assert "已恢复会话" in text and "State: Idle" in _status(pilot)


async def test_resume_locks_input_during_recovery_compaction(tmp_path):
    from treejcode.config import SessionConfig
    from treejcode.session import SessionManager
    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import ChatInput

    manager = SessionManager(tmp_path, SecurityConfig(), SessionConfig())
    saved = await manager.create_session()
    for _ in range(12):
        await saved.append_message(Message.user_text("x" * 1400))
        await saved.append_message(Message.assistant_text("answer"))
    observed = []

    async def summary():
        observed.append(app.query_one(ChatInput).read_only)
        yield TextDeltaEvent(delta="<summary>restored</summary>")
        yield MessageDoneEvent()

    agent = _agent(
        FakeLLMClient([summary()]), tmp_path, session_manager=manager, context_window_tokens=6000
    )
    await agent.new_session()
    app = TreeJCodeApp(agent)
    async with app.run_test() as pilot:
        await _send(pilot, f"/resume {saved.session_id}")
        await pilot.pause()
        assert observed == [True]
        assert not app.query_one(ChatInput).read_only
        assert "restored" in _transcript(pilot) and "State: Idle" in _status(pilot)


async def test_skill_turn(tmp_path):
    from treejcode.tools import setup_default_tools
    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import ChatInput, CommandSuggestions

    client = FakeLLMClient(
        [
            [TextDeltaEvent(delta=text), MessageDoneEvent()]
            for text in ("prior", "report", "answer", "commit message")
        ]
    )
    agent = _agent(client, tmp_path, registry=setup_default_tools(ToolRegistry()))
    async with TreeJCodeApp(agent).run_test() as pilot:
        area = pilot.app.query_one(ChatInput)
        area.set_input_text("/sk")
        await pilot.press("tab")
        assert "/skill-creator" in str(pilot.app.query_one(CommandSuggestions).content)
        area.set_input_text("/rev")
        await pilot.press("tab")
        assert area.text == "/review "
        for text in ("private", "/review 重点看并发", "follow", "/commit notes"):
            await _send(pilot, text)
            await pilot.pause()
        _, review, follow, commit = client.requests
        assert len(review.messages) == 1
        assert "补充关注点：重点看并发" in review.messages[0].text_content()
        assert [m.text_content() for m in follow.messages[-3:]] == [
            "/review 重点看并发",
            "report",
            "follow",
        ]
        assert 'name="commit"' in commit.messages[-1].text_content()
        assert {s["name"] for s in commit.tools} == {"Bash", "ReadFile", "Glob", "Grep"}
        assert "/commit notes" in _transcript(pilot)


async def test_skill_creator(tmp_path):
    from treejcode.tools import setup_default_tools
    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import PermissionPromptView

    path = ".treejcode/skills/generated.md"
    body = "---\nname: generated\ndescription: test skill\n---\nCustom SOP"
    client = FakeLLMClient(
        [
            [
                ToolUseEvent(id="w", name="WriteFile", input={"path": path, "content": body}),
                MessageDoneEvent(stop_reason="tool_use"),
            ],
            [TextDeltaEvent(delta="Created"), MessageDoneEvent()],
            [TextDeltaEvent(delta="Ran"), MessageDoneEvent()],
        ]
    )
    agent = _agent(
        client,
        tmp_path,
        registry=setup_default_tools(ToolRegistry()),
        config=AgentConfig(mode="bypassPermissions"),
        interactive_permissions=True,
    )
    async with TreeJCodeApp(agent).run_test(size=(95, 32)) as pilot:
        await _send(pilot, "/skill-creator")
        await pilot.pause()
        prompt = pilot.app.query_one(PermissionPromptView)
        panel = str(prompt.query_one("#permission-details").content)
        assert "Allow once" in panel and "Always allow" not in panel
        assert not (tmp_path / path).exists()
        await pilot.press("y")
        await pilot.pause()
        assert (tmp_path / path).read_text() == body
        assert not pilot.app.command_registry.find("generated")
        await _send(pilot, "/skills reload")
        await _send(pilot, "/generated")
        await pilot.pause()
        assert "Custom SOP" in client.requests[-1].messages[-1].text_content()
        assert "Ran" in _transcript(pilot)


async def test_escape_cancels_review(tmp_path):
    from treejcode.ui.app import TreeJCodeApp

    started = asyncio.Event()
    closed = asyncio.Event()

    async def script():
        try:
            started.set()
            await asyncio.Future()
            yield MessageDoneEvent()
        finally:
            closed.set()

    agent = _agent(FakeLLMClient([script()]), tmp_path)
    async with TreeJCodeApp(agent).run_test() as pilot:
        await _send(pilot, "/review")
        await asyncio.wait_for(started.wait(), 2)
        await pilot.press("escape")
        await asyncio.wait_for(closed.wait(), 2)
        await pilot.pause()
        assert "[Cancelled]" in _transcript(pilot) and not agent.conversation.messages


async def test_hooks_ui(tmp_path):
    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import PermissionPromptView

    root = tmp_path / ".treejcode"
    root.mkdir()
    path = root / "config.yaml"
    path.write_text("""hooks:
  - id: begin
    event: startup
    action: {type: command, command: touch mounted}
  - id: end
    event: shutdown
    action: {type: command, command: touch closed}
  - id: notify
    event: turn_start
    async: true
    action: {type: agent, prompt: hi}
  - id: gate
    event: pre_tool_use
    if: tool == writefile
    reject: true
    action: {type: prompt, message: 'blocked $FILE_PATH'}
""")

    class HookClient(FakeLLMClient):
        def stream_chat(self, **kwargs):
            if kwargs["messages"][0].text_content() == "hi":
                self._responses.appendleft([TextDeltaEvent(delta="checked"), MessageDoneEvent()])
            return super().stream_chat(**kwargs)

    client = HookClient(
        [
            [
                ToolUseEvent(id="w", name="WriteFile", input={"path": "out", "content": "x"}),
                MessageDoneEvent(stop_reason="tool_use"),
            ],
            [TextDeltaEvent(delta="done"), MessageDoneEvent()],
        ]
    )
    from treejcode.tools import setup_default_tools

    agent = _agent(
        client, tmp_path, registry=setup_default_tools(ToolRegistry()), interactive_permissions=True
    )
    async with TreeJCodeApp(agent).run_test() as pilot:
        assert (tmp_path / "mounted").exists()
        await _send(pilot, "/hooks list")
        assert "[reject]" in _transcript(pilot)
        await _send(pilot, "/hooks show gate")
        assert "blocked $FILE_PATH" in _transcript(pilot)
        path.write_text(path.read_text().replace("blocked", "refused"))
        await _send(pilot, "/hooks reload")
        assert "重新加载 4" in _transcript(pilot)
        await _send(pilot, "write")
        await pilot.pause()
        assert not pilot.app.query(PermissionPromptView)
        assert "refused out" in _transcript(pilot)
        assert "not configured" not in _transcript(pilot)
        assert "done" in _transcript(pilot)
        assert "not configured" not in repr(agent.conversation.messages)
        assert len(client.requests) == 3 and not (tmp_path / "out").exists()
    assert (tmp_path / "closed").exists()


async def test_agents_ui_preserves_input(tmp_path):
    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import ChatInput, MessageView

    client = FakeLLMClient([[ErrorEvent(message="offline failure")]])
    agent = _agent(client, tmp_path)
    async with TreeJCodeApp(agent).run_test() as pilot:
        for cmd, expected in [
            ("/agents list", "Explore"),
            ("/agents show Plan", "reference files"),
            ("/agents reload", "重新加载"),
            ("/permission mode dontAsk", "dontAsk"),
        ]:
            await _send(pilot, cmd)
            await pilot.pause()
            assert expected in _transcript(pilot)
        assert agent.mode == "dontAsk"
        area = pilot.app.query_one(ChatInput)
        area.load_text("unfinished draft")
        manager = agent.subagent_manager
        await manager.invoke(
            dict(subagent_type="Plan", prompt="go", description="inspect", run_in_background=True)
        )
        (record,) = manager.list_records()
        await record.task
        await pilot.pause()
        assert "SubAgent Plan" in _transcript(pilot) and "offline failure" in _transcript(pilot)
        assert area.text == "unfinished draft" and "State: Idle" in _status(pilot)
        assert len(client.requests) == 1
        assert any(
            s.style == "yellow" for v in pilot.app.query(MessageView) for s in v.content.spans
        )
        await _send(pilot, "/agents tasks")
        await pilot.pause()
        assert record.task_id in _transcript(pilot).split("Assistant")[-1]


async def test_worktree_command(git_repo):
    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import StatusBar

    root, _ = git_repo
    client = FakeLLMClient()
    agent = _agent(client, root)
    async with TreeJCodeApp(agent).run_test() as pilot:
        for cmd in ("/worktree create demo", "/wt enter demo", "/status"):
            await _send(pilot, cmd)
            await pilot.pause()
        bar = pilot.app.query_one(StatusBar)
        assert "WT: demo" in str(bar.render())
        assert "Worktree: demo (worktree-demo)" in _transcript(pilot)
        await _send(pilot, "/worktree exit remove")
        await pilot.pause()
        assert "WT: demo" not in str(bar.render())
        assert agent.cwd == root and not client.requests
