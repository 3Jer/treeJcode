"""Run ReAct turns and preserve valid conversation history on interruption."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import aclosing
from dataclasses import asdict, replace
from functools import partial
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from treejcode.config import AgentConfig, AgentMode, CompactionConfig
from treejcode.core._cancellation import Cancellation, RunCancelled, join_tasks
from treejcode.core.compaction import (
    CompactionResult,
    ContextCompactor,
    PostCompactAttachmentProvider,
)
from treejcode.core.compaction.spill import (
    enforce_turn_result_budget,
    spill_root,
    spill_single_result,
)
from treejcode.core.compaction.tokens import estimate_message_tokens
from treejcode.core.events import (
    AgentErrorEvent,
    AgentEvent,
    CompactionCompleteEvent,
    CompactionFailedEvent,
    CompactionStartEvent,
    CompactionStrategy,
    CompactionTrigger,
    FinishReason,
    LoopCompleteEvent,
    PermissionRequestEvent,
    SessionNoticeEvent,
    TextDeltaAgentEvent,
    ThinkingDeltaAgentEvent,
    TurnCompleteEvent,
    UsageAgentEvent,
)
from treejcode.core.prompt import (
    AssembledPrompt,
    EnvironmentContext,
    PlanModeReminderProvider,
    PromptContext,
    PromptPipeline,
    ReminderProvider,
    collect_environment,
)
from treejcode.core.scheduler import (
    TimedExecution,
    ToolEventQueue,
    execute_tool_batches,
    partition_tool_calls,
)
from treejcode.core.state import TurnDecision, classify_turn, is_max_tokens_stop
from treejcode.llm.base import (
    ErrorEvent,
    LLMClient,
    MessageDoneEvent,
    StreamEvent,
    TextDeltaEvent,
    ThinkingDeltaEvent,
    UsageEvent,
)
from treejcode.security.engine import PermissionEngine
from treejcode.security.middleware import PermissionMiddleware
from treejcode.security.models import (
    CYCLE_PERMISSION_MODES,
    ApprovalChoice,
    ApprovalHandler,
    PermissionRequest,
    SandboxMode,
    SandboxStatus,
    SecurityConfig,
)
from treejcode.security.os_sandbox import OsSandbox
from treejcode.security.rules import PermissionConfigError, RuleStore
from treejcode.session import ActiveSession, RecoveredSession, SessionManager
from treejcode.session.manager import ConversationManager, StreamTurnAccumulator
from treejcode.session.models import (
    ContentBlock,
    Message,
    TextBlock,
    ThinkingBlock,
    TokenUsage,
    ToolResultBlock,
    ToolUseBlock,
)
from treejcode.tools import Tool, ToolContext, ToolRegistry, ToolResult
from treejcode.tools.builtins.bash import BashTool

if TYPE_CHECKING:
    from treejcode.mcp.manager import MCPManager
    from treejcode.mcp.models import MCPServerStatus
    from treejcode.memory.coordinator import MemoryCoordinator

type _StreamItem = StreamEvent | Exception | asyncio.CancelledError | None


class _ResponseError(RuntimeError):
    def __init__(self, event: ErrorEvent) -> None:
        super().__init__(event.message)
        self.status_code = event.status_code
        self.error_code = event.error_code


class _EventApprovalHandler:
    def __init__(
        self,
        pending: dict[str, asyncio.Future[ApprovalChoice]],
        events: ToolEventQueue,
        iteration: int,
        cancellation: Cancellation,
    ) -> None:
        self._pending = pending
        self._events = events
        self._iteration = iteration
        self._cancellation = cancellation

    async def request_approval(self, request: PermissionRequest) -> ApprovalChoice:
        self._cancellation.check()
        future = asyncio.get_running_loop().create_future()
        self._pending[request.request_id] = future
        try:
            self._events.put_nowait(
                PermissionRequestEvent(**asdict(request), iteration=self._iteration)
            )
            choice = await future
            self._cancellation.check()
            return choice
        except asyncio.CancelledError:
            if not asyncio.current_task().cancelling():
                # The agent closed while this task was waiting on its approval.
                raise RunCancelled from None
            raise
        finally:
            self._pending.pop(request.request_id, None)


class AgentLoop:
    def __init__(
        self,
        client: LLMClient,
        conversation: ConversationManager,
        registry: ToolRegistry,
        tool_context: ToolContext,
        *,
        config: AgentConfig | None = None,
        base_system_prompt: str | None = None,
        os_name: str | None = None,
        environment: EnvironmentContext | None = None,
        prompt_pipeline: PromptPipeline | None = None,
        reminder_providers: Sequence[ReminderProvider] | None = None,
        security_config: SecurityConfig | None = None,
        approval_handler: ApprovalHandler | None = None,
        sandbox: OsSandbox | None = None,
        interactive_permissions: bool = False,
        mcp_manager: MCPManager | None = None,
        compaction_config: CompactionConfig | None = None,
        context_window_tokens: int = 200_000,
        attachment_providers: Sequence[PostCompactAttachmentProvider] | None = None,
        session_id: str | None = None,
        session_manager: SessionManager | None = None,
        active_session: ActiveSession | None = None,
        recovered_session: RecoveredSession | None = None,
        memory_coordinator: MemoryCoordinator | None = None,
        on_background_event: Callable[[AgentEvent], None] | None = None,
    ) -> None:
        self._session_manager = session_manager
        self._active_session = active_session
        self._recovered_session = recovered_session
        self._memory = memory_coordinator
        self._initialized = False
        self._initializing = asyncio.Lock()
        self._notices: list[SessionNoticeEvent] = []
        self.set_background_event_listener(on_background_event)
        self._session_id = session_id or (
            active_session.session_id if active_session else uuid4().hex[:12]
        )
        settings = (compaction_config or CompactionConfig()).model_copy()
        if settings.spill_dir is not None:
            settings.spill_dir = tool_context.cwd / settings.spill_dir
        self._compactor = ContextCompactor(
            client,
            conversation,
            cwd=tool_context.cwd,
            config=settings,
            context_window_tokens=context_window_tokens,
            attachment_providers=attachment_providers,
        )
        self._estimated_tokens = self._compactor.token_tracker.estimate_current_tokens(
            conversation.messages
        )
        self._client = client
        self._conversation = conversation
        self._registry = registry
        self._tool_context = tool_context
        self._config = config.model_copy() if config is not None else AgentConfig()
        self._os_name = os_name
        self._environment = environment
        self._mcp_manager = mcp_manager
        if prompt_pipeline is None:
            providers: list[ReminderProvider] = [
                PlanModeReminderProvider(),
                *(reminder_providers or ()),
            ]
            if self._memory:
                providers.insert(0, self._memory.prompt_provider)
            if mcp_manager is not None:
                providers.append(mcp_manager.reminder_provider)
            prompt_pipeline = PromptPipeline(
                base_system_prompt=base_system_prompt,
                providers=providers,
            )
        elif base_system_prompt is not None or reminder_providers is not None:
            raise ValueError("prompt_pipeline cannot be combined with a base prompt or reminders.")
        self._prompt_pipeline = prompt_pipeline
        self._security_config = (
            security_config
            if security_config is not None
            else sandbox.config
            if sandbox is not None
            else SecurityConfig()
        )
        self._sandbox = sandbox if sandbox is not None else OsSandbox(self._security_config)
        self._permissions: PermissionMiddleware | None = None
        self._approval_handler = approval_handler
        self._interactive_permissions = interactive_permissions
        self._pending_permissions: dict[str, asyncio.Future[ApprovalChoice]] = {}
        self._running = False

    @property
    def provider_name(self) -> str:
        return self._client.provider_name

    @property
    def model_name(self) -> str:
        return self._client.model_name

    @property
    def conversation(self) -> ConversationManager:
        return self._conversation

    @property
    def config(self) -> AgentConfig:
        return self._config.model_copy()

    @property
    def mode(self) -> AgentMode:
        return self._config.mode

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def context_window_tokens(self) -> int:
        return self._compactor.thresholds.context_window

    @property
    def estimated_context_tokens(self) -> int:
        return self._estimated_tokens

    @property
    def compaction_circuit_open(self) -> bool:
        return self._compactor.circuit_open

    def set_background_event_listener(self, listener: Callable[[AgentEvent], None] | None) -> None:
        self._listener = listener
        if self._memory:
            self._memory.set_background_event_listener(listener)

    async def initialize_session(self) -> tuple[AgentEvent, ...]:
        async with self._initializing:
            if self._initialized:
                return ()
            events: list[AgentEvent] = []
            if self._session_manager:
                await self._guard_io(
                    self._session_manager.cleanup_expired(keep_session_id=self._session_id)
                )
            recovered = self._recovered_session
            if self._memory:
                await self._guard_io(self._memory.initialize(recovered_session=recovered))
            if recovered:
                self._conversation.restore_messages(
                    recovered.messages, total_usage=recovered.total_usage
                )
                if recovered.corrupted_lines:
                    events.append(
                        SessionNoticeEvent(
                            level="warning",
                            message=f"Skipped {recovered.corrupted_lines} corrupted session lines.",
                        )
                    )
                if recovered.repaired_tool_calls:
                    events.append(
                        SessionNoticeEvent(
                            level="warning",
                            message=f"Repaired {recovered.repaired_tool_calls} tool calls.",
                        )
                    )
                if recovered.is_stale:
                    events.append(
                        SessionNoticeEvent(
                            message=f"Session last active {recovered.elapsed_hours:.1f} hours ago."
                        )
                    )
                if recovered.messages:
                    async with Cancellation(None) as cancellation:
                        prompt = await self._assemble_prompt(0, cancellation)
                        if trigger := self._compactor.trigger_for(prompt):
                            result = await self._compact(prompt, trigger, cancellation)
                            events.append(self._compaction_event(result, 0))
            self._initialized = True
            events.extend(self._take_notices())
            return tuple(events)

    async def _guard_io(self, operation: Awaitable[object]) -> None:
        try:
            await operation
        except OSError as exc:
            self._notices.append(
                SessionNoticeEvent(level="warning", message=f"Session or memory I/O failed: {exc}")
            )

    def _take_notices(self) -> list[SessionNoticeEvent]:
        notices, self._notices = self._notices, []
        return notices

    async def _on_compacted(
        self,
        trigger: CompactionTrigger,
        strategy: CompactionStrategy,
        messages: tuple[Message, ...],
    ) -> None:
        if self._active_session:
            await self._guard_io(
                self._active_session.append_compaction(trigger, strategy, messages)
            )

    async def _compact(
        self,
        prompt: AssembledPrompt,
        trigger: CompactionTrigger,
        cancellation: Cancellation,
        *,
        instructions: str | None = None,
    ) -> CompactionResult:
        result = await self._compactor.compact(
            prompt,
            trigger,
            cancellation,
            instructions=instructions,
            on_compacted=self._on_compacted,
        )
        self._estimated_tokens = result.tokens_after
        if result.status == "completed" and self._memory:
            await self._guard_io(self._memory.refresh_prompt_snapshot())
            await self._assemble_prompt(0, cancellation)
        return result

    async def _commit_assistant(
        self, blocks: list[ContentBlock], usage: TokenUsage | None = None
    ) -> Message:
        if self._active_session:
            message = Message(role="assistant", content=blocks)
            await self._guard_io(self._active_session.append_message(message, usage=usage))
        return self._conversation.commit_assistant_turn(blocks, usage)

    async def _commit_results(self, results: Sequence[ToolResultBlock]) -> None:
        if self._active_session:
            await self._guard_io(self._active_session.append_message(Message.tool_results(results)))
        self._conversation.add_tool_results(results)

    async def compact(
        self, *, instructions: str | None = None, cancel_event: asyncio.Event | None = None
    ) -> CompactionResult:
        if self._running:
            raise RuntimeError("AgentLoop is already running.")
        self._running = True
        try:
            async with Cancellation(cancel_event) as cancellation:
                cancellation.check()
                prompt = await self._assemble_prompt(0, cancellation)
                result = await self._compact(
                    prompt, "manual", cancellation, instructions=instructions
                )
                if self._listener:
                    for notice in self._take_notices():
                        self._listener(notice)
                return result
        finally:
            self._running = False

    def set_mode(self, mode: AgentMode) -> None:
        if self._running:
            raise RuntimeError("Cannot change mode while AgentLoop is running.")
        self._config.mode = mode

    def toggle_mode(self) -> AgentMode:
        modes = CYCLE_PERMISSION_MODES
        index = modes.index(self.mode) if self.mode in modes else -1
        self.set_mode(modes[(index + 1) % len(modes)])
        return self.mode

    @property
    def sandbox_status(self) -> SandboxStatus:
        return self._sandbox.status

    async def init_sandbox(self) -> SandboxStatus:
        return await self._sandbox.initialize()

    async def init_mcp(self) -> tuple[MCPServerStatus, ...]:
        if self._mcp_manager is None:
            return ()
        return await self._mcp_manager.initialize(self._registry)

    async def set_sandbox_mode(self, mode: SandboxMode) -> SandboxStatus:
        if self._running:
            raise RuntimeError("Cannot change sandbox mode while AgentLoop is running.")
        return await self._sandbox.set_mode(mode)

    def respond_permission(self, request_id: str, choice: ApprovalChoice) -> bool:
        pending = self._pending_permissions.get(request_id)
        if (
            pending is None
            or pending.done()
            or choice not in ("allow_once", "deny", "allow_always")
        ):
            return False
        pending.set_result(choice)
        return True

    async def aclose(self) -> None:
        for pending in self._pending_permissions.values():
            pending.cancel()
        try:
            if self._memory:
                await self._memory.aclose()
        finally:
            try:
                if self._mcp_manager is not None:
                    await self._mcp_manager.aclose()
            finally:
                await self._client.aclose()

    async def run(
        self, user_message: str, *, cancel_event: asyncio.Event | None = None
    ) -> AsyncGenerator[AgentEvent, None]:
        if self._running:
            raise RuntimeError("AgentLoop is already running.")
        if cancel_event is not None and cancel_event.is_set():
            yield self._complete("cancelled", 0)
            return

        self._running = True
        try:
            for event in await self.initialize_session():
                yield event
            self._conversation.validate_user_turn()
            if self._active_session:
                await self._guard_io(
                    self._active_session.append_message(Message.user_text(user_message))
                )
            self._conversation.begin_user_turn(user_message)
            touched: list[str] = []
            accumulator = StreamTurnAccumulator()
            pending: StreamTurnAccumulator | None = accumulator
            tool_uses: list[ToolUseBlock] = []
            results: dict[str, ToolResultBlock] = {}
            iteration = 0
            final_text = ""
            try:
                async with Cancellation(cancel_event) as cancellation:
                    await cancellation.wait(self.init_sandbox())
                    await cancellation.wait(self.init_mcp())
                    for next_iteration in range(1, self._config.max_iterations + 1):
                        cancellation.check()
                        iteration = next_iteration
                        prompt = await self._assemble_prompt(iteration, cancellation)
                        trigger = self._compactor.trigger_for(prompt)
                        for attempt in range(2):
                            if trigger:
                                yield CompactionStartEvent(
                                    trigger=trigger,
                                    tokens_before=self._estimated_tokens,
                                    context_window=self.context_window_tokens,
                                    iteration=iteration,
                                )
                                result = await self._compact(prompt, trigger, cancellation)
                                if result.status == "completed":
                                    prompt = await self._assemble_prompt(iteration, cancellation)
                                yield self._compaction_event(result, iteration)
                            try:
                                async with aclosing(
                                    self._stream_turn(prompt, accumulator, iteration, cancellation)
                                ) as stream:
                                    async for event in stream:
                                        yield event
                                break
                            except _ResponseError as exc:
                                if (
                                    attempt
                                    or exc.error_code != "prompt_too_long"
                                    or not self._compactor.config.enabled
                                ):
                                    raise
                                accumulator = StreamTurnAccumulator()
                                pending = accumulator
                                trigger = "emergency"

                        blocks = accumulator.blocks
                        stop_reason = accumulator.stop_reason
                        has_calls = classify_turn(blocks, stop_reason) == TurnDecision.CONTINUE
                        iteration_limit = has_calls and iteration == self._config.max_iterations
                        if iteration_limit:
                            assistant = await self._recover_stream(
                                accumulator, "[Max iterations reached]", force=True
                            )
                            assert assistant is not None
                        else:
                            call_ids = [
                                block.id for block in blocks if isinstance(block, ToolUseBlock)
                            ]
                            if len(call_ids) != len(set(call_ids)):
                                raise ValueError("The response contains duplicate tool call IDs.")
                            assistant = await self._commit_assistant(blocks, accumulator.usage)

                        self._compactor.token_tracker.record_api_usage(
                            accumulator.usage, len(prompt.messages)
                        )
                        self._estimated_tokens = self._compactor.estimate(
                            prompt
                        ) + estimate_message_tokens(assistant)
                        pending = None
                        tool_uses = assistant.tool_uses()
                        text = assistant.text_content()
                        yield TurnCompleteEvent(
                            iteration=iteration,
                            stop_reason=stop_reason,
                            has_tool_use=has_calls,
                            text=text,
                        )
                        if iteration_limit:
                            finish_reason: FinishReason = "max_iterations"
                            final_text = text
                            break
                        if not has_calls:
                            finish_reason = (
                                "max_tokens" if is_max_tokens_stop(stop_reason) else "completed"
                            )
                            final_text = text
                            break

                        batches = partition_tool_calls(tool_uses, self._registry)
                        policy_error = await cancellation.wait(self._load_permissions())
                        tool_queue: ToolEventQueue = asyncio.Queue()
                        handler = None
                        if self._interactive_permissions and self._approval_handler is None:
                            handler = _EventApprovalHandler(
                                self._pending_permissions, tool_queue, iteration, cancellation
                            )
                        async with aclosing(
                            execute_tool_batches(
                                batches,
                                config=self._config,
                                cancellation=cancellation,
                                iteration=iteration,
                                results=results,
                                authorize=partial(
                                    self._process_tool, handler=handler, policy_error=policy_error
                                ),
                                events=tool_queue,
                            )
                        ) as tool_events:
                            async for event in tool_events:
                                yield event
                        ordered = await cancellation.wait(
                            enforce_turn_result_budget(
                                [results[call.id] for call in tool_uses],
                                {call.id: call.name for call in tool_uses},
                                config=self._compactor.config,
                                session_id=self._session_id,
                            )
                        )
                        await self._commit_results(ordered)
                        touched.extend(
                            f"{call.name} {call.input.get('path', '')}"[:256] for call in tool_uses
                        )
                        tool_uses = []
                        results.clear()
                        accumulator = StreamTurnAccumulator()
                        pending = accumulator
            except RunCancelled:
                await self._recover(pending, tool_uses, results, "[Cancelled]")
                finish_reason = "cancelled"
            except Exception as exc:
                await self._recover(pending, tool_uses, results, "[Error]")
                status_code = exc.status_code if isinstance(exc, _ResponseError) else None
                yield AgentErrorEvent(
                    message=str(exc) or type(exc).__name__,
                    status_code=status_code,
                    iteration=iteration,
                )
                finish_reason = "error"
            except BaseException:
                await self._recover(pending, tool_uses, results, "[Cancelled]")
                raise

            for notice in self._take_notices():
                yield notice
            try:
                yield self._complete(finish_reason, iteration, final_text)
            finally:
                if finish_reason == "completed" and self._memory:
                    self._memory.schedule_post_turn(user_message, final_text, touched)
        finally:
            self._running = False

    def _compaction_event(
        self, result: CompactionResult, iteration: int
    ) -> CompactionCompleteEvent | CompactionFailedEvent:
        if result.strategy is None:
            return CompactionFailedEvent(
                trigger=result.trigger,
                reason=result.reason or "No older history to compact.",
                consecutive_failures=self._compactor.consecutive_failures,
                circuit_open=self.compaction_circuit_open,
                iteration=iteration,
            )
        return CompactionCompleteEvent(
            trigger=result.trigger,
            strategy=result.strategy,
            tokens_before=result.tokens_before,
            tokens_after=self._estimated_tokens,
            messages_before=result.messages_before,
            messages_after=result.messages_after,
            reinjected_files=result.reinjected_files,
            iteration=iteration,
        )

    async def _assemble_prompt(self, iteration: int, cancellation: Cancellation) -> AssembledPrompt:
        if self._environment is None:
            self._environment = await cancellation.wait(
                collect_environment(self._tool_context.cwd, os_name=self._os_name)
            )
        if self._mcp_manager is None:
            tools = self._registry.get_schemas()
            available_tools = tuple(tool.name for tool in self._registry.list_tools())
        else:
            tools = self._mcp_manager.visible_tool_schemas(self._registry)
            available_tools = self._mcp_manager.visible_tool_names(self._registry)
        prompt = self._prompt_pipeline.assemble(
            environment=self._environment,
            messages=self._conversation.messages,
            tools=tools or None,
            context=PromptContext(
                cwd=self._tool_context.cwd,
                mode=self.mode,
                plan_file=self._config.plan_file,
                iteration=iteration,
                available_tools=available_tools,
            ),
        )
        self._estimated_tokens = self._compactor.estimate(prompt)
        return prompt

    async def _stream_turn(
        self,
        prompt: AssembledPrompt,
        accumulator: StreamTurnAccumulator,
        iteration: int,
        cancellation: Cancellation,
    ) -> AsyncGenerator[ThinkingDeltaAgentEvent | TextDeltaAgentEvent | UsageAgentEvent, None]:
        previous_usage = self._conversation.total_usage
        demand = asyncio.Event()
        closing = asyncio.Event()
        events: asyncio.Queue[_StreamItem] = asyncio.Queue()
        reader = asyncio.create_task(
            self._read_provider_stream(prompt, demand, closing, events, cancellation)
        )
        try:
            while True:
                cancellation.check()
                demand.set()
                event = await cancellation.wait(events.get())
                if event is None:
                    raise RuntimeError("The response stream ended unexpectedly.")
                if isinstance(event, BaseException):
                    raise event
                accumulator.consume(event)
                match event:
                    case ThinkingDeltaEvent(delta=delta):
                        yield ThinkingDeltaAgentEvent(delta=delta, iteration=iteration)
                    case TextDeltaEvent(delta=delta):
                        yield TextDeltaAgentEvent(delta=delta, iteration=iteration)
                    case UsageEvent():
                        turn_usage = accumulator.usage
                        yield UsageAgentEvent(
                            turn_usage=turn_usage,
                            total_usage=previous_usage + turn_usage,
                            iteration=iteration,
                        )
                    case ErrorEvent():
                        raise _ResponseError(event)
                    case MessageDoneEvent():
                        return
        finally:
            if not reader.done() and not reader.cancelling() and not closing.is_set():
                reader.cancel()
            await join_tasks(reader)

    async def _read_provider_stream(
        self,
        prompt: AssembledPrompt,
        demand: asyncio.Event,
        closing: asyncio.Event,
        events: asyncio.Queue[_StreamItem],
        cancellation: Cancellation,
    ) -> None:
        # Keep stream creation, iteration and closure in one task and read only on demand.
        try:
            cancellation.check()
            stream = self._client.stream_chat(
                system_prompt=prompt.system_prompt,
                messages=prompt.messages,
                tools=prompt.tools,
            )
            try:
                while True:
                    await demand.wait()
                    demand.clear()
                    cancellation.check()
                    event = await anext(stream, None)
                    if event is None or isinstance(event, (ErrorEvent, MessageDoneEvent)):
                        break
                    events.put_nowait(event)
            finally:
                closing.set()
                close = getattr(stream, "aclose", None)
                if close is not None:
                    await close()
        except (Exception, asyncio.CancelledError) as exc:
            events.put_nowait(exc)
            if isinstance(exc, asyncio.CancelledError):
                raise
        else:
            events.put_nowait(event)

    async def _load_permissions(self) -> str | None:
        if self._permissions is None:
            try:
                store = await asyncio.to_thread(
                    RuleStore, self._tool_context.cwd, self._security_config
                )
            except (PermissionConfigError, ValueError, OSError) as exc:
                return str(exc)
            self._permissions = PermissionMiddleware(
                PermissionEngine(store, plan_file=self._config.plan_file),
                get_mode=lambda: self.mode,
                sandbox_auto_allow=lambda: self.sandbox_status.effective_mode == "auto_allow",
                approval_handler=self._approval_handler,
            )
        return None

    async def _process_tool(
        self,
        call: ToolUseBlock,
        execute: TimedExecution,
        *,
        handler: ApprovalHandler | None,
        policy_error: str | None,
    ) -> ToolResult:
        result = await self._authorize_tool(
            call, execute, handler=handler, policy_error=policy_error
        )
        config = self._compactor.config
        spill = await spill_single_result(
            call.name,
            result.content,
            config=config,
            session_id=self._session_id,
            tool_use_id=call.id,
        )
        return result.model_copy(update={"content": spill.content})

    async def _authorize_tool(
        self,
        call: ToolUseBlock,
        execute: TimedExecution,
        *,
        handler: ApprovalHandler | None,
        policy_error: str | None,
    ) -> ToolResult:
        if error := self._registry.validate_call(call.name, call.input):
            return error
        if policy_error is not None:
            return ToolResult(content=f"Permission denied: {policy_error}", is_error=True)
        tool = self._registry.get(call.name)
        assert tool is not None and self._permissions is not None
        if call.name == "Bash" and self._sandbox.requires_wrapper:
            if reason := self._sandbox.unavailable_reason:
                return ToolResult(content=reason, is_error=True)
            if not isinstance(tool, BashTool):
                return ToolResult(
                    content="Bash cannot run without the active OS sandbox.", is_error=True
                )

        async def approved(
            approved_tool: Tool, params: dict[str, Any], context: ToolContext
        ) -> ToolResult:
            result = await execute(
                partial(self._execute_registered, approved_tool, params, context)
            )
            if not result.is_error and approved_tool.name in ("ReadFile", "WriteFile", "EditFile"):

                def record() -> None:
                    self._compactor.file_tracker.record_tool_access(
                        approved_tool.name,
                        params,
                        context,
                        is_error=False,
                        spill_root=spill_root(self._compactor.config),
                    )

                await asyncio.to_thread(record)
            return result

        return await self._permissions(
            tool,
            call.input,
            self._tool_context,
            approved,
            tool_use_id=call.id,
            approval_handler=handler,
        )

    async def _execute_registered(
        self, tool: Tool, params: dict[str, Any], context: ToolContext
    ) -> ToolResult:
        if tool.name == "Bash" and self._sandbox.requires_wrapper:
            context = replace(context, command_wrapper=self._sandbox)
        return await self._registry.execute(tool.name, params, context)

    async def _recover_stream(
        self, accumulator: StreamTurnAccumulator, fallback: str, *, force: bool = False
    ) -> Message | None:
        safe_blocks = [block for block in accumulator.blocks if not isinstance(block, ToolUseBlock)]
        for block in safe_blocks:
            if isinstance(block, ThinkingBlock) and not block.signature:
                block.is_partial = True
        has_content = any(
            (isinstance(block, TextBlock) and block.text)
            or (isinstance(block, ThinkingBlock) and block.thinking)
            for block in safe_blocks
        )
        if has_content:
            return await self._commit_assistant(safe_blocks, accumulator.usage)
        if force or any(
            isinstance(block, ToolResultBlock) for block in self._conversation.messages[-1].content
        ):
            return await self._commit_assistant([TextBlock(text=fallback)], accumulator.usage)
        if self._active_session:
            await self._guard_io(self._active_session.append_rollback())
        self._conversation.abort_pending_turn()
        return None

    async def _recover(
        self,
        pending: StreamTurnAccumulator | None,
        tool_uses: Sequence[ToolUseBlock],
        results: dict[str, ToolResultBlock],
        fallback: str,
    ) -> None:
        if pending is not None:
            await self._recover_stream(pending, fallback)
        if tool_uses:
            message = (
                "Tool execution cancelled by user."
                if fallback == "[Cancelled]"
                else "Tool execution interrupted by an error."
            )
            await self._commit_results(
                [
                    results.get(call.id)
                    or ToolResultBlock(tool_use_id=call.id, content=message, is_error=True)
                    for call in tool_uses
                ]
            )
            await self._commit_assistant([TextBlock(text=fallback)])

    def _complete(
        self, reason: FinishReason, iteration: int, final_text: str = ""
    ) -> LoopCompleteEvent:
        return LoopCompleteEvent(
            finish_reason=reason,
            iterations=iteration,
            final_text=final_text,
            total_usage=self._conversation.total_usage,
        )
