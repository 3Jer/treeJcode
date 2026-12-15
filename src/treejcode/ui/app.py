"""Textual application consuming the agent event stream."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass, field
from os.path import commonprefix

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import TextArea

from treejcode.commands import (
    CommandDispatcher,
    CommandRegistry,
    NoticeLevel,
    ParsedCommand,
    create_default_registry,
    parse_command,
)
from treejcode.commands.builtins.core_cmds import format_compaction
from treejcode.core import (
    AgentErrorEvent,
    AgentEvent,
    AgentLoop,
    CompactionCompleteEvent,
    CompactionFailedEvent,
    CompactionStartEvent,
    HookExecutionEvent,
    LoopCompleteEvent,
    MemoryUpdatedEvent,
    PermissionRequestEvent,
    SessionNoticeEvent,
    SubAgentEvent,
    TeamEvent,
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
    CommandSuggestions,
    ConversationView,
    MessageView,
    PermissionPromptView,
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
    prompt: PermissionPromptView | None = None


class _AppUIController:
    """Keep notices out of conversation history and defer prompts until dispatch returns."""

    def __init__(self, app: TreeJCodeApp) -> None:
        self.app = app
        self.pending_skill: tuple[str, str, str | None] | None = None
        self.pending_prompt: tuple[str, str | None] | None = None

    def add_system_message(self, text: str, *, level: NoticeLevel = "info") -> None:
        if level == "error":
            self.pending_prompt = None
            self.pending_skill = None
        if not self.app._shutting_down:
            style = {"info": "dim", "warning": "yellow", "error": "bold red"}[level]
            self.app._show_notice(text, style=style)

    async def clear_transcript(self) -> None:
        await self.app.query_one(ConversationView).remove_children()

    async def sync_transcript(self) -> None:
        await self.clear_transcript()
        await self.app._mount_history()

    def send_user_message(self, prompt: str, *, display_text: str | None = None) -> None:
        self.pending_prompt = (prompt, display_text)

    def invoke_skill(
        self, skill_name: str, args: str = "", *, display_text: str | None = None
    ) -> None:
        self.pending_skill = (skill_name, args, display_text)

    def refresh_status(self) -> None:
        if not self.app._shutting_down:
            self.app._update_status(self.app.agent.conversation.total_usage, "Idle")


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
    PermissionPromptView {
        height: auto;
        max-height: 12;
        border: round $warning;
        padding: 0 1;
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

    def __init__(
        self, agent: AgentLoop, *, command_registry: CommandRegistry | None = None
    ) -> None:
        super().__init__()
        self.agent = agent
        self.command_registry = command_registry or create_default_registry()
        self.command_dispatcher = CommandDispatcher(self.command_registry)
        self._command_task: asyncio.Task[None] | None = None
        self._command_cancel: asyncio.Event | None = None
        self._reply: _Reply | None = None
        self._shutting_down = False
        self._agent_closed = False

    def compose(self) -> ComposeResult:
        yield ConversationView()
        yield CommandSuggestions()
        yield ChatInput()
        yield StatusBar(
            self.agent.provider_name,
            self.agent.model_name,
            self.agent.conversation.total_usage,
            mode=self.agent.mode,
            sandbox=self.agent.sandbox_status.effective_mode,
        )

    async def on_mount(self) -> None:
        status = await self.agent.init_sandbox()
        if status.fallback_reason is not None:
            self._show_notice(status.fallback_reason, style="dim")
        for server in await self.agent.init_mcp():
            if server.state == "failed":
                self._show_notice(
                    f"MCP server '{server.name}' failed to connect: {server.error}", style="dim"
                )
        self.agent.set_background_event_listener(self._background_notice)
        await self.agent.emit_startup()
        events = await self.agent.initialize_session()
        await self.agent.init_skills(self.command_registry)
        await self._mount_history()
        for event in events:
            self._render_event(event, _Reply(self.agent.conversation.total_usage))
        self._update_status(self.agent.conversation.total_usage, "Idle")
        self.query_one(ChatInput).focus()
        self.query_one(ConversationView).follow_latest()

    async def _mount_history(self) -> None:
        transcript = self.query_one(ConversationView)
        await transcript.mount_all(
            MessageView(m.role, m.content) for m in self.agent.conversation.messages
        )
        transcript.follow_latest()

    def on_chat_input_complete_requested(self, event: ChatInput.CompleteRequested) -> None:
        area = self.query_one(ChatInput)
        popup = self.query_one(CommandSuggestions)
        if area.slash_prefix() != event.prefix:
            return
        candidates = self.command_registry.complete(event.prefix)
        if len(candidates) == 1:
            area.set_input_text(candidates[0].insert_text + " ")
        elif candidates:
            prefix = commonprefix([c.insert_text for c in candidates])
            if len(prefix) > len(event.prefix) + 1:
                area.set_input_text(prefix)
            popup.show_candidates(candidates)
            return
        popup.clear_candidates()

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        if isinstance(event.text_area, ChatInput) and event.text_area.slash_prefix() is None:
            self.query_one(CommandSuggestions).clear_candidates()

    async def on_chat_input_submitted(self, event: ChatInput.Submitted) -> None:
        if self._reply is not None or self._command_task is not None or self._shutting_down:
            return
        self.query_one(CommandSuggestions).clear_candidates()
        parsed = parse_command(event.text)
        if parsed is None:
            self._start_agent_turn(event.text)
            return
        controller = _AppUIController(self)
        target = self.command_dispatcher.resolve(parsed)
        if target and target.cancellable:
            self.query_one(ChatInput).read_only = True
            state = "Compacting..." if target.name == "compact" else f"Running /{target.name}..."
            self._update_status(self.agent.conversation.total_usage, state)
            self._command_cancel = asyncio.Event()
            self._command_task = asyncio.create_task(
                self._run_cancellable_command(parsed, controller, target.name)
            )
            return
        area = self.query_one(ChatInput)
        area.read_only = True
        try:
            await self.command_dispatcher.dispatch(parsed, agent=self.agent, ui=controller)
        finally:
            area.read_only = False
        self._handoff(controller)

    async def _run_cancellable_command(
        self, parsed: ParsedCommand, controller: _AppUIController, name: str
    ) -> None:
        try:
            await self.command_dispatcher.dispatch(
                parsed, agent=self.agent, ui=controller, cancel_event=self._command_cancel
            )
            if self._command_cancel is not None and self._command_cancel.is_set():
                return
        except asyncio.CancelledError:
            notice = "[Compaction cancelled]" if name == "compact" else f"[/{name} cancelled]"
            controller.add_system_message(notice)
            return
        finally:
            self._command_task = None
            self._command_cancel = None
            if not self._shutting_down:
                self.query_one(ChatInput).read_only = False
                controller.refresh_status()
        self._handoff(controller)

    def _handoff(self, controller: _AppUIController) -> None:
        if self._shutting_down:
            return
        if controller.pending_skill:
            name, args, display = controller.pending_skill
            self._start_skill_turn(name, args, display_text=display)
        elif controller.pending_prompt:
            prompt, display = controller.pending_prompt
            self._start_agent_turn(prompt, display_text=display)

    def _start_agent_turn(self, text: str, *, display_text: str | None = None) -> None:
        reply = self._begin_reply(display_text or text)
        stream = self.agent.run(text, cancel_event=reply.cancel_event)
        reply.task = asyncio.create_task(self._consume_reply(stream, reply))

    def _start_skill_turn(self, name: str, args: str, *, display_text: str | None = None) -> None:
        reply = self._begin_reply(display_text or f"/{name} {args}".strip())
        stream = self.agent.run_skill(
            name, args, display_text=display_text, cancel_event=reply.cancel_event
        )
        reply.task = asyncio.create_task(self._consume_reply(stream, reply))

    def _begin_reply(self, text: str) -> _Reply:
        self.query_one(ChatInput).read_only = True
        user = Message.user_text(text)
        self._mount_in_transcript(MessageView(user.role, user.content))
        reply = _Reply(usage=self.agent.conversation.total_usage)
        self._reply = reply
        self._update_status(reply.usage, reply.state)
        return reply

    async def _consume_reply(self, stream: AsyncGenerator[AgentEvent, None], reply: _Reply) -> None:
        try:
            async with aclosing(stream):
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
                self._dismiss_permission(reply)
                self.query_one(ChatInput).read_only = False
                self._update_status(reply.usage, "Idle")

    def _background_notice(self, event: AgentEvent) -> None:
        if self._shutting_down:
            return
        if isinstance(event, TeamEvent):
            label = {
                "team_created": "已创建",
                "team_deleted": "已解散",
                "member_idle": "空闲",
                "member_error": "异常",
                "message_for_lead": "消息",
            }.get(event.kind)
            if label:
                detail = " ".join(event.message.split())[:160]
                who = f" · {event.member_name}" if event.member_name else ""
                self._show_notice(
                    f"[Team {event.team_name}{who} · {label}] {detail}".strip(),
                    style="yellow" if event.kind == "member_error" else "dim",
                )
            if self._reply is None:
                self._update_status(self.agent.conversation.total_usage, "Idle")
        elif isinstance(event, SubAgentEvent):
            detail = f" — {event.message}" if event.message else ""
            self._show_notice(
                f"[SubAgent {event.agent_type} ({event.task_id}) · {event.status}] "
                f"{event.description}{detail}",
                style="yellow" if event.status in ("failed", "cancelled") else "dim",
            )
        elif isinstance(event, HookExecutionEvent):
            if event.status in ("rejected", "failed", "skipped"):
                self._show_notice(
                    f"[Hook {event.hook_id} · {event.event} · {event.status}] {event.message}",
                    style="dim",
                )
        elif isinstance(event, SessionNoticeEvent):
            self._show_notice(event.message, style="yellow" if event.level == "warning" else "dim")
        elif isinstance(event, MemoryUpdatedEvent):
            if event.source == "extraction":
                detail = ", ".join((*event.added, *event.updated, *event.deleted))
                notice = f"[Memory saved: {detail}]"
            else:
                notice = (
                    f"[Memory consolidated: +{len(event.added)} "
                    f"~{len(event.updated)} -{len(event.deleted)}]"
                )
            self._show_notice(notice, style="dim")

    def _render_event(self, event: AgentEvent, reply: _Reply) -> None:
        match event:
            case (
                SessionNoticeEvent()
                | MemoryUpdatedEvent()
                | HookExecutionEvent()
                | SubAgentEvent()
                | TeamEvent()
            ):
                self._background_notice(event)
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
            case PermissionRequestEvent():
                if not reply.cancel_event.is_set():
                    prompt = PermissionPromptView(event)
                    reply.prompt = prompt
                    self.mount(prompt, before=self.query_one(ChatInput))
                    prompt.focus()
            case UsageAgentEvent():
                if event.iteration > reply.iteration:
                    self._start_iteration(reply, event.iteration)
                reply.usage = event.total_usage
            case CompactionStartEvent():
                if event.trigger == "emergency" and event.iteration == reply.iteration:
                    if reply.view is not None:
                        reply.view.remove()
                    self._start_iteration(reply, event.iteration)
                reply.state = "Compacting..."
                self._show_notice(f"[Compacting context ({event.trigger})...]", style="dim")
            case CompactionCompleteEvent():
                reply.state = "Thinking..."
                reply.usage = self.agent.conversation.total_usage
                self._show_notice(format_compaction(event), style="dim")
            case CompactionFailedEvent():
                reply.state = "Thinking..."
                paused = " Compact paused." if event.circuit_open else ""
                self._show_notice(f"[Compaction failed: {event.reason}{paused}]", style="yellow")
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
        self._update_status(
            reply.usage, "Waiting for approval..." if reply.prompt is not None else reply.state
        )

    def on_permission_prompt_view_decided(self, event: PermissionPromptView.Decided) -> None:
        reply = self._reply
        if reply is not None and reply.prompt is event.prompt:
            self.agent.respond_permission(event.prompt.request.request_id, event.choice)
            self._dismiss_permission(reply)
            self._update_status(reply.usage, reply.state)

    def _dismiss_permission(self, reply: _Reply) -> None:
        if reply.prompt is not None:
            reply.prompt.remove()
            reply.prompt = None
            self.query_one(ChatInput).focus()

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

    def _show_notice(self, notice: str, *, style: str | None = None) -> None:
        view = MessageView("assistant")
        view.set_content((), notice, notice_style=style)
        self._mount_in_transcript(view)

    def _stop_tool_views(self, reply: _Reply, notice: str) -> None:
        for view in reply.tools.values():
            view.set_interrupted(notice)
        reply.tools.clear()

    def _update_status(self, usage: TokenUsage, state: ChatState) -> None:
        snapshot = self.agent.live_status_snapshot()
        self.query_one(StatusBar).set_status(
            usage,
            state,
            mode=snapshot.mode,
            sandbox=snapshot.sandbox_status.effective_mode,
            context_tokens=snapshot.estimated_context_tokens,
            context_window=snapshot.context_window_tokens,
            compaction_circuit_open=snapshot.compaction_circuit_open,
            active_worktree=snapshot.active_worktree_name,
            team_summary=snapshot.team_summary,
        )

    def action_cancel_turn(self) -> None:
        if self._reply is not None:
            self._reply.cancel_event.set()
            self._dismiss_permission(self._reply)
        elif self._command_cancel is not None:
            self._command_cancel.set()
        else:
            self.query_one(CommandSuggestions).clear_candidates()

    def action_toggle_mode(self) -> None:
        if (
            self._reply is None
            and self._command_task is None
            and not self.agent.is_running
            and not self._shutting_down
        ):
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
        if self._command_task is not None:
            task = self._command_task
            if self._command_cancel is not None:
                self._command_cancel.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if not self._agent_closed:
            self._agent_closed = True
            await self.agent.aclose()
