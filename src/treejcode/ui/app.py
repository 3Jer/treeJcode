"""Textual application consuming the agent event stream."""

from __future__ import annotations

import asyncio
from contextlib import aclosing
from dataclasses import dataclass, field

from textual.app import App, ComposeResult
from textual.binding import Binding

from treejcode.core import (
    AgentErrorEvent,
    AgentEvent,
    AgentLoop,
    LoopCompleteEvent,
    TextDeltaAgentEvent,
    ThinkingDeltaAgentEvent,
    ToolResultEvent,
    ToolUseStartEvent,
    UsageAgentEvent,
)
from treejcode.session.models import Message, TextBlock, ThinkingBlock, TokenUsage
from treejcode.ui.widgets import (
    ChatInput,
    ChatState,
    ConversationView,
    MessageView,
    StatusBar,
    ToolCallView,
)


@dataclass
class _Reply:
    usage: TokenUsage
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None
    state: ChatState = "Thinking..."
    iteration: int = 0
    view: MessageView | None = None
    blocks: list[TextBlock | ThinkingBlock] = field(default_factory=list)
    tools: dict[str, ToolCallView] = field(default_factory=dict)
    error_shown: bool = False


class TreeJCodeApp(App[None]):
    TITLE = "treeJcode"
    BINDINGS = [
        Binding("escape", "cancel_turn", show=False, priority=True),
        Binding("shift+tab", "toggle_mode", show=False, priority=True),
        Binding("ctrl+c", "quit", show=False, priority=True),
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
    ToolCallView {
        height: auto;
        margin: 0 0 1 2;
    }
    ChatInput {
        height: 5;
        border: round $accent;
        background: $surface;
    }
    StatusBar {
        dock: bottom;
        height: auto;
        padding: 0 1;
        background: $panel;
        color: $text-muted;
        text-wrap: nowrap;
        text-overflow: ellipsis;
    }
    """

    def __init__(self, agent: AgentLoop) -> None:
        super().__init__()
        self.agent = agent
        self._reply: _Reply | None = None
        self._shutting_down = False
        self._agent_closed = False

    def compose(self) -> ComposeResult:
        yield ConversationView(
            *(
                MessageView(message.role, message.content)
                for message in self.agent.conversation.messages
            )
        )
        yield ChatInput()
        yield StatusBar(
            self.agent.provider_name,
            self.agent.model_name,
            self.agent.conversation.total_usage,
            mode=self.agent.mode,
        )

    def on_mount(self) -> None:
        self.query_one(ChatInput).focus()
        self.query_one(ConversationView).follow_latest()

    def on_chat_input_submitted(self, event: ChatInput.Submitted) -> None:
        if self._reply is not None or self._shutting_down:
            return
        self.query_one(ChatInput).read_only = True
        user = Message.user_text(event.text)
        self._mount_in_transcript(MessageView(user.role, user.content))
        reply = _Reply(usage=self.agent.conversation.total_usage)
        self._reply = reply
        self._update_status(reply.usage, reply.state)
        reply.task = asyncio.create_task(self._consume_reply(event.text, reply))

    async def _consume_reply(self, text: str, reply: _Reply) -> None:
        try:
            async with aclosing(self.agent.run(text, cancel_event=reply.cancel_event)) as stream:
                async for event in stream:
                    if not self._shutting_down:
                        self._render_event(event, reply)
        except Exception as exc:
            if not self._shutting_down:
                self._show_notice(f"[Error] {exc or type(exc).__name__}")
                self._stop_tool_views(reply, "[Error]")
        finally:
            self._reply = None
            if not self._shutting_down:
                self.query_one(ChatInput).read_only = False
                self._update_status(reply.usage, "Idle")

    def _render_event(self, event: AgentEvent, reply: _Reply) -> None:
        match event:
            case TextDeltaAgentEvent() | ThinkingDeltaAgentEvent():
                self._show_delta(event, reply)
            case ToolUseStartEvent():
                view = ToolCallView()
                view.set_running(event.name, event.input)
                self._mount_in_transcript(view)
                reply.tools[event.tool_use_id] = view
                reply.state = (
                    f"Running tools (Turn {event.iteration}/{self.agent.config.max_iterations})..."
                )
            case ToolResultEvent():
                view = reply.tools.pop(event.tool_use_id)
                view.set_result(event.content, event.is_error, event.duration_ms)
                self.query_one(ConversationView).follow_latest()
            case UsageAgentEvent():
                if event.iteration > reply.iteration:
                    self._start_iteration(reply, event.iteration)
                reply.usage = event.total_usage
            case AgentErrorEvent():
                status = f" ({event.status_code})" if event.status_code is not None else ""
                self._show_notice(f"[Error]{status} {event.message}")
                reply.error_shown = True
            case LoopCompleteEvent():
                reply.usage = event.total_usage
                notice = {
                    "cancelled": "[Cancelled]",
                    "max_iterations": "[Max iterations reached]",
                    "max_tokens": "[Output truncated: max tokens reached]",
                    "error": "[Error]",
                }.get(event.finish_reason)
                if notice:
                    self._stop_tool_views(reply, notice)
                    if not reply.error_shown:
                        self._show_notice(notice)
        self._update_status(reply.usage, reply.state)

    def _show_delta(
        self, event: TextDeltaAgentEvent | ThinkingDeltaAgentEvent, reply: _Reply
    ) -> None:
        if event.iteration > reply.iteration:
            self._start_iteration(reply, event.iteration)
        if reply.view is None:
            reply.view = MessageView("assistant")
            self._mount_in_transcript(reply.view)
        last = reply.blocks[-1] if reply.blocks else None
        if isinstance(event, TextDeltaAgentEvent):
            if isinstance(last, TextBlock):
                last.text += event.delta
            else:
                reply.blocks.append(TextBlock(text=event.delta))
            reply.state = "Streaming..."
        else:
            if isinstance(last, ThinkingBlock):
                last.thinking += event.delta
            else:
                reply.blocks.append(ThinkingBlock(thinking=event.delta))
            reply.state = "Thinking..."
        reply.view.set_content(reply.blocks)
        self.query_one(ConversationView).follow_latest()

    def _start_iteration(self, reply: _Reply, iteration: int) -> None:
        reply.iteration = iteration
        reply.blocks.clear()
        reply.view = None
        reply.state = "Thinking..."

    def _mount_in_transcript(self, view: MessageView | ToolCallView) -> None:
        transcript = self.query_one(ConversationView)
        transcript.mount(view)
        transcript.follow_latest()

    def _show_notice(self, notice: str) -> None:
        view = MessageView("assistant")
        view.set_content((), notice)
        self._mount_in_transcript(view)

    def _stop_tool_views(self, reply: _Reply, notice: str) -> None:
        for view in reply.tools.values():
            view.set_interrupted(notice)
        reply.tools.clear()

    def _update_status(self, usage: TokenUsage, state: ChatState) -> None:
        self.query_one(StatusBar).set_status(usage, state, mode=self.agent.mode)

    def action_cancel_turn(self) -> None:
        if self._reply is not None:
            self._reply.cancel_event.set()

    def action_toggle_mode(self) -> None:
        if self._reply is None and not self.agent.is_running and not self._shutting_down:
            self.agent.toggle_mode()
            self._update_status(self.agent.conversation.total_usage, "Idle")

    async def action_quit(self) -> None:
        await self._close_agent()
        self.exit()

    async def on_unmount(self) -> None:
        await self._close_agent()

    async def _close_agent(self) -> None:
        self._shutting_down = True
        reply = self._reply
        if reply is not None and reply.task is not None:
            reply.cancel_event.set()
            await asyncio.gather(reply.task, return_exceptions=True)
        if not self._agent_closed:
            self._agent_closed = True
            await self.agent.aclose()
