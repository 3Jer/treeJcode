"""Textual application consuming the unified conversation stream."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from textual.app import App, ComposeResult
from textual.binding import Binding

from treejcode.llm.base import (
    ErrorEvent,
    LLMClient,
    MessageDoneEvent,
    TextDeltaEvent,
    ThinkingDeltaEvent,
)
from treejcode.session.manager import ConversationManager, StreamTurnAccumulator
from treejcode.session.models import TokenUsage
from treejcode.ui.widgets import ChatInput, ChatState, ConversationView, MessageView, StatusBar


@dataclass
class _Reply:
    view: MessageView
    accumulator: StreamTurnAccumulator = field(default_factory=StreamTurnAccumulator)
    task: asyncio.Task[None] | None = None
    state: ChatState = "Thinking..."


class TreeJCodeApp(App[None]):
    TITLE = "treeJcode"
    BINDINGS = [
        Binding("ctrl+c", "cancel_or_quit", show=False, priority=True),
        Binding("ctrl+q", "quit", show=False, priority=True),
    ]
    CSS = """
    Screen {
        layout: vertical;
    }
    ConversationView {
        height: 1fr;
        padding: 0 1;
        overflow-x: hidden;
    }
    MessageView {
        height: auto;
        margin: 0 0 1 0;
        padding: 0 1;
    }
    ChatInput {
        height: 5;
        border: round $accent;
        background: $surface;
    }
    StatusBar {
        dock: bottom;
        height: 1;
        padding: 0 1;
        background: $panel;
        color: $text-muted;
        text-wrap: nowrap;
        text-overflow: ellipsis;
    }
    """

    def __init__(
        self,
        client: LLMClient,
        conversation: ConversationManager,
        system_prompt: str | None = None,
    ) -> None:
        super().__init__()
        self.client = client
        self.conversation = conversation
        self.system_prompt = system_prompt
        self._reply: _Reply | None = None
        self._client_closed = False

    def compose(self) -> ComposeResult:
        yield ConversationView(
            *(MessageView(message.role, message.content) for message in self.conversation.messages)
        )
        yield ChatInput()
        yield StatusBar(
            self.client.provider_name, self.client.model_name, self.conversation.total_usage
        )

    def on_mount(self) -> None:
        self.query_one(ChatInput).focus()
        self.query_one(ConversationView).follow_latest()

    def on_chat_input_submitted(self, event: ChatInput.Submitted) -> None:
        if self._reply is not None:
            return
        user = self.conversation.begin_user_turn(event.text)
        reply = _Reply(view=MessageView("assistant"))
        self._reply = reply
        transcript = self.query_one(ConversationView)
        transcript.mount(MessageView(user.role, user.content), reply.view)
        transcript.follow_latest()
        self.query_one(ChatInput).read_only = True
        self.query_one(StatusBar).set_status(self.conversation.total_usage, reply.state)
        reply.task = asyncio.create_task(self._stream_reply(reply))

    async def _stream_reply(self, reply: _Reply) -> None:
        try:
            notice = await self._read_reply(reply)
        except Exception as exc:
            notice = f"[Error] {exc or type(exc).__name__}"
        self._finish_reply(reply, notice)

    async def _read_reply(self, reply: _Reply) -> str:
        stream = self.client.stream_chat(
            system_prompt=self.system_prompt, messages=self.conversation.messages
        )
        try:
            async for event in stream:
                reply.accumulator.consume(event)
                if isinstance(event, MessageDoneEvent):
                    return ""
                if isinstance(event, ErrorEvent):
                    status = f" ({event.status_code})" if event.status_code is not None else ""
                    return f"[Error]{status} {event.message}"

                if isinstance(event, (TextDeltaEvent, ThinkingDeltaEvent)):
                    reply.state = (
                        "Streaming..." if isinstance(event, TextDeltaEvent) else "Thinking..."
                    )
                    reply.view.set_content(reply.accumulator.blocks)
                    self.query_one(ConversationView).follow_latest()
                usage = reply.accumulator.usage
                total = self.conversation.total_usage
                self.query_one(StatusBar).set_status(
                    TokenUsage(
                        input_tokens=total.input_tokens + usage.input_tokens,
                        output_tokens=total.output_tokens + usage.output_tokens,
                    ),
                    reply.state,
                )
        finally:
            close = getattr(stream, "aclose", None)
            if close is not None:
                await close()
        return "[Error] The response stream ended unexpectedly."

    def _finish_reply(self, reply: _Reply, notice: str, *, render: bool = True) -> None:
        blocks = reply.accumulator.blocks
        usage = reply.accumulator.usage
        if notice:
            self.conversation.abort_pending_turn(blocks, usage)
        else:
            self.conversation.commit_assistant_turn(blocks, usage)
        self._reply = None

        if render:
            reply.view.set_content(blocks, notice)
            self.query_one(ConversationView).follow_latest()
            self.query_one(ChatInput).read_only = False
            self.query_one(StatusBar).set_status(self.conversation.total_usage, "Idle")

    async def _cancel_reply(self, *, render: bool) -> None:
        reply = self._reply
        if reply is None:
            return
        if reply.task is not None:
            reply.task.cancel()
            await asyncio.gather(reply.task, return_exceptions=True)
        if self._reply is reply:
            self._finish_reply(reply, "[Cancelled]", render=render)

    async def action_cancel_or_quit(self) -> None:
        if self._reply is not None:
            await self._cancel_reply(render=True)
        else:
            await self.action_quit()

    async def action_quit(self) -> None:
        await self._close_client()
        self.exit()

    async def on_unmount(self) -> None:
        await self._close_client()

    async def _close_client(self) -> None:
        await self._cancel_reply(render=False)
        if not self._client_closed:
            self._client_closed = True
            await self.client.aclose()
