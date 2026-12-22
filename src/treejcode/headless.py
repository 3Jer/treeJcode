"""Single-prompt execution and provider-independent JSONL traces."""

import asyncio
import json
import logging
import os
import sys
import time
from collections.abc import Sequence
from contextlib import AsyncExitStack, aclosing, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

from treejcode._disk import finish_io
from treejcode.config import AgentMode, AppConfig
from treejcode.core import AgentLoop
from treejcode.core._cancellation import join_tasks
from treejcode.core.events import (
    AgentEvent,
    CompactionCompleteEvent,
    CompactionFailedEvent,
    FinishReason,
    LoopCompleteEvent,
    SubAgentEvent,
    TextDeltaAgentEvent,
    ThinkingDeltaAgentEvent,
    ToolResultEvent,
    ToolUseStartEvent,
    TurnCompleteEvent,
    UsageAgentEvent,
)
from treejcode.llm.base import LLMClient, create_llm_client
from treejcode.mcp import MCPManager
from treejcode.security.os_sandbox import OsSandbox
from treejcode.session import SessionManager
from treejcode.session.manager import ConversationManager
from treejcode.session.models import TokenUsage, ToolUseBlock
from treejcode.tools import ToolContext, ToolRegistry, setup_default_tools
from treejcode.worktree import WorktreeError
from treejcode.worktree.git_ops import resolve_repo_anchor


def _usage(usage: TokenUsage) -> dict[str, int]:
    return {
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cache_read_tokens": usage.cache_read_input_tokens,
        "cache_write_tokens": usage.cache_creation_input_tokens,
    }


@dataclass
class _Turn:
    number: int
    started: float
    text: list[str] = field(default_factory=list)
    thinking: list[str] = field(default_factory=list)
    calls: list[ToolUseBlock] = field(default_factory=list)
    results: list[ToolResultEvent] = field(default_factory=list)
    usage: TokenUsage = field(default_factory=TokenUsage)
    responded: bool = False


class HeadlessEventRecorder:
    def __init__(self, output: TextIO, model: str, *, api_key: str = "") -> None:
        self._output = output
        self._model = model
        self._api_key = api_key
        self._turn = _Turn(0, time.monotonic())
        self.mark_turn_start()
        self._total = TokenUsage()
        self.finish_reason: FinishReason | None = None

    def _redact(self, value: Any, *, arguments: bool = False) -> Any:
        if isinstance(value, str):
            if "=" in value:
                for name, raw in os.environ.items():
                    if raw and name in value:
                        value = value.replace(f"{name}={raw}", f"{name}=[REDACTED]")
            if self._api_key:
                value = value.replace(self._api_key, "[REDACTED]")
            return value
        if isinstance(value, dict):
            return {
                self._redact(k) if arguments else k: self._redact(
                    v, arguments=arguments or k == "arguments"
                )
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [self._redact(v, arguments=arguments) for v in value]
        return value

    def mark_turn_start(self) -> None:
        # No engine event precedes the first delta. Keep the candidate start
        # until an iteration is observed, so errors never invent another turn.
        self._started = time.monotonic()
        self._timestamp = datetime.now(UTC).isoformat()

    async def _emit(self, kind: str, **fields: Any) -> None:
        timestamp = self._timestamp if kind == "turn_start" else datetime.now(UTC).isoformat()

        def write() -> None:
            # Protocol enums must remain parseable even with short local API keys.
            data = {
                key: val
                if key
                in {
                    "finish_reason",
                    "trigger",
                    "strategy",
                    "status",
                    "error_kind",
                    "blocked_by_security",
                    "security_layer",
                }
                else self._redact(val)
                for key, val in fields.items()
            }
            record = dict(type=kind, turn=self._turn.number, timestamp=timestamp, **data)
            self._output.write(json.dumps(record, ensure_ascii=False) + "\n")
            self._output.flush()

        await finish_io(write)

    async def handle(self, event: AgentEvent, *, calls: Sequence[ToolUseBlock] = ()) -> None:
        iteration = getattr(event, "iteration", 0)
        if iteration > self._turn.number:
            self._turn = _Turn(iteration, self._started)
            await self._emit("turn_start")
        turn = self._turn
        match event:
            case ThinkingDeltaAgentEvent():
                turn.thinking.append(event.delta)
            case TextDeltaAgentEvent():
                turn.text.append(event.delta)
            case UsageAgentEvent():
                turn.usage = event.turn_usage
                self._total = event.total_usage
            case ToolUseStartEvent() if not turn.responded:
                turn.calls.append(
                    ToolUseBlock(id=event.tool_use_id, name=event.name, input=event.input)
                )
            case TurnCompleteEvent():
                if calls:
                    turn.calls = list(calls)
                await self._response(event.text)
            case ToolResultEvent():
                if turn.responded:
                    await self._result(event)
                else:
                    turn.results.append(event)
            case CompactionCompleteEvent() | CompactionFailedEvent():
                await self._emit(
                    "compact_event",
                    status="ok" if isinstance(event, CompactionCompleteEvent) else "error",
                    **event.model_dump(exclude={"type", "iteration", "reinjected_files", "usage"}),
                    **({"usage": _usage(event.usage)} if event.usage is not None else {}),
                )
            case SubAgentEvent():
                await self._emit("subagent", **event.model_dump(exclude={"type"}))
            case LoopCompleteEvent():
                self._total = event.total_usage
                await self.finish(event.finish_reason, event.iterations, event.final_text)

    async def _response(self, message: str) -> None:
        turn = self._turn
        await self._emit(
            "llm_response",
            model=self._model,
            message=message,
            reasoning="".join(turn.thinking) or None,
            tool_calls=[{"id": c.id, "name": c.name, "arguments": c.input} for c in turn.calls],
            usage=_usage(turn.usage),
            latency_ms=max(0, int((time.monotonic() - turn.started) * 1000)),
        )
        turn.responded = True
        for result in turn.results:
            await self._result(result)
        turn.results.clear()

    async def _result(self, event: ToolResultEvent) -> None:
        extra: dict[str, Any] = {}
        error_kind = event.metadata.get("error_kind")
        if isinstance(error_kind, str) and error_kind:
            extra["error_kind"] = error_kind
        if event.metadata.get("blocked_by_security") is True:
            extra["blocked_by_security"] = True
            layer = event.metadata.get("security_layer")
            if isinstance(layer, str) and layer:
                extra["security_layer"] = layer
        await self._emit(
            "tool_result",
            tool_call_id=event.tool_use_id,
            tool_name=event.name,
            content=event.content,
            is_error=event.is_error,
            latency_ms=max(0, event.duration_ms),
            **extra,
        )
        self.mark_turn_start()

    async def finish(
        self, reason: FinishReason, iterations: int | None = None, message: str = ""
    ) -> None:
        if self.finish_reason is not None:
            return
        turn = self._turn
        if not turn.responded and (turn.text or turn.thinking or turn.calls or turn.results):
            await self._response("".join(turn.text))
        await self._emit(
            "final",
            finish_reason=reason,
            iterations=turn.number if iterations is None else iterations,
            message=message,
            usage=_usage(self._total),
        )
        self.finish_reason = reason


@dataclass(frozen=True, slots=True)
class HeadlessRunOptions:
    prompt_file: Path
    output_jsonl: Path
    cwd: Path
    model: str | None = None
    permission_mode: AgentMode | None = None
    max_iterations: int | None = None
    no_hooks: bool = False
    no_mcp: bool = False
    no_memory: bool = True
    enable_session: bool = False


def _configure(options: HeadlessRunOptions, config: AppConfig) -> AppConfig:
    result = config.model_copy(deep=True)
    if options.model is not None:
        result.llm.model = options.model
    if options.permission_mode is not None:
        result.agent.mode = options.permission_mode
    elif "TREEJCODE_PERMISSION_MODE" not in os.environ:
        # A project .env alone must not grant unattended write access.
        result.agent.mode = "dontAsk"
    if options.max_iterations is not None:
        result.agent.max_iterations = options.max_iterations
    if options.no_hooks:
        result.hooks.enabled = False
    return result


async def _build_agent(
    options: HeadlessRunOptions, config: AppConfig, cwd: Path, client: LLMClient
) -> AgentLoop:
    root = cwd
    if config.worktree.enabled or config.team.enabled:
        with suppress(WorktreeError):
            anchor = await resolve_repo_anchor(cwd, timeout=config.worktree.git_timeout_seconds)
            if anchor:
                root = anchor.repo_root

    manager = active = None
    if options.enable_session:
        manager = SessionManager(root, config.security, config.session)
        active = await manager.create_session(provider=config.llm.provider, model=config.llm.model)

    sandbox = OsSandbox(config.security)
    mcp = (
        None
        if options.no_mcp
        else MCPManager(cwd=cwd, security_config=config.security, settings=config.mcp)
    )
    return AgentLoop(
        client=client,
        model_override=options.model,
        conversation=ConversationManager(),
        registry=setup_default_tools(ToolRegistry(), bash_command_wrapper=sandbox),
        tool_context=ToolContext(cwd=cwd),
        config=config.agent,
        compaction_config=config.compaction,
        skill_config=config.skills,
        hook_config=config.hooks,
        subagent_config=config.subagents,
        worktree_config=config.worktree,
        team_config=config.team,
        anchor_root=root,
        context_window_tokens=config.llm.context_window_tokens,
        base_system_prompt=config.llm.system_prompt,
        security_config=config.security,
        sandbox=sandbox,
        interactive_permissions=False,
        memory_coordinator=None,
        session_manager=manager,
        active_session=active,
        mcp_manager=mcp,
    )


def _open_trace(path: Path) -> TextIO:
    path.parent.mkdir(parents=True, exist_ok=True)
    return path.open("w", encoding="utf-8")


def _guard_external_logs(stack: AsyncExitStack) -> None:
    # Hook failures and MCP diagnostics can include arbitrary subprocess output.
    # Scope the filters to this task and its children, including during teardown.
    active = ContextVar("headless", default=False)
    stack.callback(active.reset, active.set(True))

    def allow(record: logging.LogRecord) -> bool:
        return not active.get()

    for module in ("hooks.engine", "mcp.manager", "mcp.client", "mcp.transport"):
        logger = logging.getLogger(f"treejcode.{module}")
        logger.addFilter(allow)
        stack.callback(logger.removeFilter, allow)


async def run_headless(
    options: HeadlessRunOptions,
    app_config: AppConfig,
    *,
    client: LLMClient | None = None,
) -> int:
    config = _configure(options, app_config)
    if client is None and not config.llm.api_key.strip():
        print("Set TREEJCODE_API_KEY or the provider API key.", file=sys.stderr)
        return 2
    try:
        cwd = await asyncio.to_thread(options.cwd.resolve)
        if not await asyncio.to_thread(cwd.is_dir):
            raise ValueError
    except (OSError, ValueError, RuntimeError):
        print("--cwd must be an existing directory.", file=sys.stderr)
        return 2
    try:
        prompt = await asyncio.to_thread(options.prompt_file.read_text, encoding="utf-8")
        if not prompt.strip():
            raise ValueError
    except (OSError, ValueError):
        print("--prompt-file must contain non-empty UTF-8 text.", file=sys.stderr)
        return 2

    try:
        output = await finish_io(lambda: _open_trace(options.output_jsonl))
    except (OSError, ValueError):
        print("Cannot open --output-jsonl for writing.", file=sys.stderr)
        return 1

    try:
        async with AsyncExitStack() as stack:
            stack.push_async_callback(finish_io, output.close)
            _guard_external_logs(stack)
            recorder = HeadlessEventRecorder(output, config.llm.model, api_key=config.llm.api_key)
            stack.push_async_callback(recorder.finish, "error")
            try:
                await _execute(options, config, cwd, prompt, client, recorder)
            except asyncio.CancelledError:
                await recorder.finish("cancelled")
                raise
    except Exception:
        # Exceptions from providers and external tools can contain credentials.
        print("Headless execution failed.", file=sys.stderr)
        return 1
    return 0 if recorder.finish_reason == "completed" else 1


async def _execute(
    options: HeadlessRunOptions,
    config: AppConfig,
    cwd: Path,
    prompt: str,
    client: LLMClient | None,
    recorder: HeadlessEventRecorder,
) -> None:
    agent = None
    try:
        if client is None:
            client = await finish_io(lambda: create_llm_client(config.llm))
        agent = await _build_agent(options, config, cwd, client)
        await agent.init_sandbox()
        await agent.init_skills()
        if not options.no_mcp:
            await agent.init_mcp()
        recorder.mark_turn_start()
        async with aclosing(agent.run(prompt)) as events:
            async for event in events:
                # The assistant is committed before the scheduler starts each batch.
                # A serial batch can finish before later tool starts are visible.
                calls = ()
                if isinstance(event, TurnCompleteEvent) and event.has_tool_use:
                    calls = agent.conversation.messages[-1].tool_uses()
                await recorder.handle(event, calls=calls)
    finally:
        owner = agent if agent is not None else client
        if owner is not None:
            closing = asyncio.create_task(owner.aclose())
            await join_tasks(closing)
            closing.result()
