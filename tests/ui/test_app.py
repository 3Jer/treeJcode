import asyncio

import pytest

from treejcode.llm.base import (
    ErrorEvent,
    MessageDoneEvent,
    TextDeltaEvent,
    ThinkingDeltaEvent,
    ThinkingSignatureEvent,
    UsageEvent,
)
from treejcode.llm.fake import FakeLLMClient
from treejcode.session.manager import ConversationManager
from treejcode.session.models import Message, TokenUsage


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


async def test_live_thinking_then_reply_and_multiturn_history():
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
    app = TreeJCodeApp(client, conversation, "System prompt")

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
        assert client.requests[1].messages[0].text_content() == "First question"
        assert client.requests[1].messages[1].text_content() == "First answer [literal]"
        assert client.requests[1].messages[1].content[0].signature == "signed"
        assert client.requests[1].messages[2].text_content() == "Follow-up question"
        assert client.requests[1].system_prompt == "System prompt"
    assert client.closed


@pytest.mark.parametrize("key", ["shift+enter", "ctrl+j"])
async def test_newline_key_inserts_at_cursor_and_only_enter_submits(key):
    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import ChatInput

    client = FakeLLMClient([[TextDeltaEvent(delta="Answer"), MessageDoneEvent()]])
    async with TreeJCodeApp(client, ConversationManager()).run_test() as pilot:
        area = pilot.app.query_one(ChatInput)
        await pilot.press("space", "enter")
        assert client.requests == []

        area.clear()
        await pilot.press("a", key, "b")
        assert area.text == "a\nb"
        assert client.requests == []

        await pilot.press("enter")
        await pilot.pause()
        assert client.requests[0].messages[0].text_content() == "a\nb"
        assert area.text == ""


@pytest.mark.parametrize("partial", [False, True])
async def test_ctrl_c_cancels_stream_keeps_app_open_and_allows_next_turn(partial):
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
    async with TreeJCodeApp(client, conversation).run_test() as pilot:
        await _send(pilot, "Interrupted question")
        await asyncio.wait_for(waiting.wait(), timeout=2)
        await _send(pilot, "Ignored during streaming")
        assert len(client.requests) == 1

        await pilot.press("ctrl+c")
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


async def test_idle_ctrl_c_exits_and_closes_client():
    from treejcode.ui.app import TreeJCodeApp

    client = FakeLLMClient()
    app = TreeJCodeApp(client, ConversationManager())
    async with app.run_test() as pilot:
        await pilot.press("ctrl+c")
        assert client.closed
    assert not app.is_running


@pytest.mark.parametrize("quit_key", ["ctrl+q", None])
async def test_shutdown_cancels_stream_before_closing_client(quit_key):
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
    app = TreeJCodeApp(client, conversation)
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
async def test_stream_error_returns_to_idle_with_valid_history(partial):
    from treejcode.ui.app import TreeJCodeApp

    events = [TextDeltaEvent(delta="Partial")] if partial else []
    events.append(ErrorEvent(message="Provider unavailable", status_code=429))
    client = FakeLLMClient([events, [TextDeltaEvent(delta="Retry answer"), MessageDoneEvent()]])
    conversation = ConversationManager()
    async with TreeJCodeApp(client, conversation).run_test() as pilot:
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


async def test_conversation_scrolls_to_latest_line_while_streaming():
    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import ConversationView

    visible = asyncio.Event()
    finish = asyncio.Event()

    async def reply():
        yield TextDeltaEvent(delta="Long answer\n" * 40 + "Latest line")
        visible.set()
        await finish.wait()
        yield MessageDoneEvent()

    async with TreeJCodeApp(FakeLLMClient([reply()]), ConversationManager()).run_test(
        size=(60, 15)
    ) as pilot:
        await _send(pilot, "Question")
        await asyncio.wait_for(visible.wait(), timeout=2)
        await pilot.pause()
        view = pilot.app.query_one(ConversationView)
        assert view.max_scroll_y > 0
        assert view.scroll_y == view.max_scroll_y
        finish.set()


async def test_status_keeps_streaming_state_visible_in_an_80_column_terminal():
    from treejcode.ui.app import TreeJCodeApp
    from treejcode.ui.widgets import StatusBar

    waiting = asyncio.Event()

    async def reply():
        yield UsageEvent(usage=TokenUsage(input_tokens=1200, output_tokens=420))
        yield TextDeltaEvent(delta="Partial")
        waiting.set()
        await asyncio.Future()

    client = FakeLLMClient([reply()], provider_name="anthropic", model_name="claude-sonnet-4-6")
    async with TreeJCodeApp(client, ConversationManager()).run_test(size=(80, 24)) as pilot:
        await _send(pilot, "Question")
        await asyncio.wait_for(waiting.wait(), timeout=2)
        await pilot.pause()

        rendered = pilot.app.query_one(StatusBar).render_line(0).text
        assert "anthropic" in rendered
        assert "Tokens: 1200 in / 420 out (Total: 1620)" in rendered
        assert "State: Streaming..." in rendered
