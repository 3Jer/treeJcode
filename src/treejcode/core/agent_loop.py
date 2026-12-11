"""Run ReAct turns and preserve valid conversation history on interruption."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing
from dataclasses import asdict, replace
from functools import partial
from typing import TYPE_CHECKING, Any

from treejcode.config import AgentConfig, AgentMode
from treejcode.core._cancellation import Cancellation, RunCancelled, join_tasks
from treejcode.core.events import (
    AgentErrorEvent,
    AgentEvent,
    FinishReason,
    LoopCompleteEvent,
    PermissionRequestEvent,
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
from treejcode.session.manager import ConversationManager, StreamTurnAccumulator
from treejcode.session.models import (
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

type _StreamItem = StreamEvent | Exception | asyncio.CancelledError | None


class _ResponseError(RuntimeError):
    def __init__(self, event: ErrorEvent) -> None:
        super().__init__(event.message)
        self.status_code = event.status_code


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
    ) -> None:
        self._client = client
        self._conversation = conversation
        self._registry = registry
        self._tool_context = tool_context
        self._config = config.model_copy() if config is not None else AgentConfig()
        self._os_name = os_name
        self._environment = environment
        self._mcp_manager = mcp_manager
        if prompt_pipeline is None:
            providers = [PlanModeReminderProvider(), *(reminder_providers or ())]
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
            self._conversation.begin_user_turn(user_message)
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
                        async with aclosing(
                            self._stream_turn(accumulator, iteration, cancellation)
                        ) as stream:
                            async for event in stream:
                                yield event

                        blocks = accumulator.blocks
                        stop_reason = accumulator.stop_reason
                        has_calls = classify_turn(blocks, stop_reason) == TurnDecision.CONTINUE
                        iteration_limit = has_calls and iteration == self._config.max_iterations
                        if iteration_limit:
                            assistant = self._recover_stream(
                                accumulator, "[Max iterations reached]", force=True
                            )
                            assert assistant is not None
                        else:
                            call_ids = [
                                block.id for block in blocks if isinstance(block, ToolUseBlock)
                            ]
                            if len(call_ids) != len(set(call_ids)):
                                raise ValueError("The response contains duplicate tool call IDs.")
                            assistant = self._conversation.commit_assistant_turn(
                                blocks, accumulator.usage
                            )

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
                                    self._authorize_tool, handler=handler, policy_error=policy_error
                                ),
                                events=tool_queue,
                            )
                        ) as tool_events:
                            async for event in tool_events:
                                yield event
                        self._conversation.add_tool_results(
                            [results[call.id] for call in tool_uses]
                        )
                        tool_uses = []
                        results.clear()
                        accumulator = StreamTurnAccumulator()
                        pending = accumulator
            except RunCancelled:
                self._recover(pending, tool_uses, results, "[Cancelled]")
                finish_reason = "cancelled"
            except Exception as exc:
                self._recover(pending, tool_uses, results, "[Error]")
                status_code = exc.status_code if isinstance(exc, _ResponseError) else None
                yield AgentErrorEvent(
                    message=str(exc) or type(exc).__name__,
                    status_code=status_code,
                    iteration=iteration,
                )
                finish_reason = "error"
            except BaseException:
                self._recover(pending, tool_uses, results, "[Cancelled]")
                raise

            yield self._complete(finish_reason, iteration, final_text)
        finally:
            self._running = False

    async def _stream_turn(
        self, accumulator: StreamTurnAccumulator, iteration: int, cancellation: Cancellation
    ) -> AsyncGenerator[ThinkingDeltaAgentEvent | TextDeltaAgentEvent | UsageAgentEvent, None]:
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
                            total_usage=TokenUsage(
                                input_tokens=previous_usage.input_tokens + turn_usage.input_tokens,
                                output_tokens=previous_usage.output_tokens
                                + turn_usage.output_tokens,
                            ),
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
            return await execute(partial(self._execute_registered, approved_tool, params, context))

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

    def _recover_stream(
        self, accumulator: StreamTurnAccumulator, fallback: str, *, force: bool = False
    ) -> Message | None:
        safe_blocks = [block for block in accumulator.blocks if not isinstance(block, ToolUseBlock)]
        for block in safe_blocks:
            if isinstance(block, ThinkingBlock) and not block.signature:
                block.is_partial = True
        if force or any(
            isinstance(block, ToolResultBlock) for block in self._conversation.messages[-1].content
        ):
            if not any(
                (isinstance(block, TextBlock) and block.text)
                or (isinstance(block, ThinkingBlock) and block.thinking)
                for block in safe_blocks
            ):
                safe_blocks = [TextBlock(text=fallback)]
            return self._conversation.commit_assistant_turn(safe_blocks, accumulator.usage)
        self._conversation.abort_pending_turn(safe_blocks, accumulator.usage)
        return None

    def _recover(
        self,
        pending: StreamTurnAccumulator | None,
        tool_uses: Sequence[ToolUseBlock],
        results: dict[str, ToolResultBlock],
        fallback: str,
    ) -> None:
        if pending is not None:
            self._recover_stream(pending, fallback)
        if tool_uses:
            message = (
                "Tool execution cancelled by user."
                if fallback == "[Cancelled]"
                else "Tool execution interrupted by an error."
            )
            self._conversation.add_tool_results(
                [
                    results.get(call.id)
                    or ToolResultBlock(tool_use_id=call.id, content=message, is_error=True)
                    for call in tool_uses
                ]
            )
            self._conversation.commit_assistant_turn([TextBlock(text=fallback)])

    def _complete(
        self, reason: FinishReason, iteration: int, final_text: str = ""
    ) -> LoopCompleteEvent:
        return LoopCompleteEvent(
            finish_reason=reason,
            iterations=iteration,
            final_text=final_text,
            total_usage=self._conversation.total_usage,
        )
