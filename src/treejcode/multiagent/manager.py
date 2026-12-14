"""Per-session catalog, delegation and background task ownership."""

import asyncio
import logging
from collections.abc import Callable, Sequence
from pathlib import Path
from time import time_ns
from typing import Any
from uuid import uuid4

from treejcode.config import SubAgentConfig
from treejcode.core.events import SubAgentEvent
from treejcode.security.models import PermissionMode, SecurityConfig
from treejcode.session.models import Message, TokenUsage
from treejcode.tools import Tool, ToolRegistry, ToolResult

from .filters import filter_definition_tools, resolve_subagent_model, validate_agent_invocation
from .fork import build_forked_messages
from .loader import discover_agents
from .models import (
    AgentDefinition,
    AgentDiscoveryResult,
    AgentLoadWarning,
    ForkParentSnapshot,
    QuerySource,
    SubAgentError,
    SubAgentOutcome,
    SubAgentRunRecord,
    SubAgentSpawnSpec,
    TaskNotification,
)
from .provider import SubAgentReminderProvider
from .runner import ChildAgentRunner


class SubAgentManager:
    def __init__(
        self,
        cwd: Path,
        security_config: SecurityConfig,
        config: SubAgentConfig,
        runner: ChildAgentRunner,
        *,
        on_event: Callable[[SubAgentEvent], None] | None = None,
        on_usage: Callable[[TokenUsage], None] | None = None,
    ) -> None:
        self._cwd = cwd
        self._security = security_config
        self.config = config
        self._runner = runner
        self._on_event = on_event
        self._on_usage = on_usage
        self._catalog: AgentDiscoveryResult | None = None
        self._records: dict[str, SubAgentRunRecord] = {}
        self._background_tasks: set[asyncio.Task[SubAgentOutcome]] = set()
        self.reminder_provider = SubAgentReminderProvider(self.list_definitions, config)

    async def initialize(self) -> AgentDiscoveryResult:
        return self._catalog or await self.reload()

    async def reload(self) -> AgentDiscoveryResult:
        self._catalog = await discover_agents(self._cwd, self._security, self.config)
        return self._catalog

    def list_definitions(self) -> tuple[AgentDefinition, ...]:
        return tuple(self._catalog.definitions.values()) if self._catalog else ()

    def get_definition(self, name: str) -> AgentDefinition | None:
        return self._catalog.definitions.get(name.lower()) if self._catalog else None

    def warnings(self) -> tuple[AgentLoadWarning, ...]:
        return self._catalog.warnings if self._catalog else ()

    def list_records(self) -> tuple[SubAgentRunRecord, ...]:
        return tuple(self._records.values())

    @property
    def running_count(self) -> int:
        return sum(record.status == "running" for record in self._records.values())

    def _resolve(
        self,
        params: dict[str, Any],
        depth: int,
        parent_tools: ToolRegistry | Sequence[Tool],
        parent_mode: PermissionMode,
        snapshot: ForkParentSnapshot | None,
    ) -> SubAgentSpawnSpec:
        prompt = params.get("prompt", "")
        description = params.get("description", "").strip()
        if not prompt.strip() or not description:
            raise SubAgentError("Agent requires non-empty prompt and description.")
        name = params.get("subagent_type", "").strip()
        agent = self.get_definition(name) if name else None
        if name and not agent:
            raise SubAgentError(f"Unknown subagent type: {name}")
        turns = params.get(
            "max_turns", (agent and agent.max_turns) or self.config.default_max_turns
        )
        if type(turns) is not int or turns < 1:
            raise SubAgentError("max_turns must be a positive integer.")
        task_id = f"sa_{uuid4().hex[:12]}"
        turns = min(turns, self.config.max_turns_limit)
        if not agent:
            if snapshot is None:
                raise SubAgentError("Fork requires a parent turn snapshot.")
            return SubAgentSpawnSpec(
                task_id,
                "fork",
                description,
                prompt,
                "fork",
                "fork",
                depth,
                True,
                turns,
                parent_mode,
                None,
                snapshot.system_prompt,
                None,
                snapshot,
                build_forked_messages(snapshot.messages, prompt),
            )
        mode = "plan" if parent_mode == "plan" else agent.permission_mode or parent_mode
        # A project file cannot grant itself automatic writes. User definitions
        # and explicit allow rules are still evaluated by the child policy.
        if (
            agent.source == "project"
            and parent_mode in ("default", "dontAsk")
            and mode == "acceptEdits"
        ):
            mode = parent_mode
        allowed = filter_definition_tools(
            parent_tools, agent, effective_mode=mode, depth=depth, max_depth=self.config.max_depth
        )
        return SubAgentSpawnSpec(
            task_id,
            agent.name,
            description,
            prompt,
            "fresh",
            "subagent",
            depth,
            agent.background or params.get("run_in_background", False),
            turns,
            mode,
            resolve_subagent_model(params.get("model") or agent.model, config=self.config),
            agent.system_prompt,
            allowed,
        )

    async def invoke(
        self,
        params: dict[str, Any],
        *,
        query_source: QuerySource = "main",
        depth: int = 0,
        parent_messages: Sequence[Message] = (),
        parent_tools: ToolRegistry | Sequence[Tool] = (),
        parent_mode: PermissionMode = "default",
        fork_snapshot: ForkParentSnapshot | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> ToolResult:
        try:
            validate_agent_invocation(
                params,
                query_source=query_source,
                depth=depth,
                parent_messages=parent_messages,
                config=self.config,
            )
            spec = self._resolve(params, depth + 1, parent_tools, parent_mode, fork_snapshot)
            if (
                spec.background
                and sum(not t.done() for t in self._background_tasks)
                >= self.config.max_background_tasks
            ):
                raise SubAgentError("Background subagent limit reached (max_background_tasks).")
        except SubAgentError as exc:
            return ToolResult(content=str(exc), is_error=True)
        record = SubAgentRunRecord(
            spec.task_id,
            spec.agent_type,
            spec.description,
            spec.background,
            "running",
            time_ns() // 1_000_000,
            cancel_event=asyncio.Event() if spec.background else cancel_event,
        )
        self._records[spec.task_id] = record
        self._emit(record)
        if not spec.background:
            await self._run(spec, record)
            return self._result(record)
        task = asyncio.create_task(self._run(spec, record), name=spec.task_id)
        record.task = task
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return ToolResult(
            content=f"Background {spec.agent_type} started. task_id: {spec.task_id}",
            metadata={"task_id": spec.task_id, "background": True, "agent_type": spec.agent_type},
        )

    def _emit(self, r: SubAgentRunRecord) -> None:
        if self._on_event is None:
            return
        event = SubAgentEvent(
            task_id=r.task_id,
            agent_type=r.agent_type,
            description=r.description,
            background=r.background,
            iterations=r.iterations,
            status="started" if r.status == "running" else r.status,
            message=r.error,
        )
        try:
            self._on_event(event)
        except Exception:
            logging.getLogger(__name__).exception("Subagent event listener failed")

    async def _run(self, spec: SubAgentSpawnSpec, r: SubAgentRunRecord) -> SubAgentOutcome:
        try:
            outcome = await self._runner.run_spec(spec, cancel_event=r.cancel_event)
        except asyncio.CancelledError:
            self._finish(
                r,
                SubAgentOutcome(
                    r.task_id,
                    r.agent_type,
                    r.description,
                    "cancelled",
                    "",
                    "cancelled",
                    0,
                    TokenUsage(),
                ),
            )
            raise
        except Exception as exc:
            outcome = SubAgentOutcome(
                r.task_id,
                r.agent_type,
                r.description,
                "failed",
                "",
                "error",
                0,
                TokenUsage(),
                str(exc) or type(exc).__name__,
            )
        self._finish(r, outcome)
        return outcome

    def _finish(self, r: SubAgentRunRecord, outcome: SubAgentOutcome) -> None:
        r.finished_at_ms = time_ns() // 1_000_000
        r.status, r.finish_reason, r.iterations = (
            outcome.status,
            outcome.finish_reason,
            outcome.iterations,
        )
        r.final_text, r.error, r.usage = outcome.final_text, outcome.error, outcome.usage
        if self._on_usage:
            self._on_usage(r.usage)
        if r.background:
            self.reminder_provider.enqueue(
                TaskNotification(
                    r.task_id,
                    r.agent_type,
                    r.description,
                    outcome.status,
                    r.final_text,
                    r.iterations,
                    r.error,
                )
            )
        self._emit(r)

    def _result(self, r: SubAgentRunRecord, *, include_status: bool = False) -> ToolResult:
        text = r.error or r.final_text or r.status
        return ToolResult(
            content=f"{r.task_id} [{r.status}]\n{text}" if include_status else text,
            is_error=r.status in {"failed", "cancelled"},
            metadata={
                "task_id": r.task_id,
                "agent_type": r.agent_type,
                "status": r.status,
                "mode": "fork" if r.agent_type == "fork" else "fresh",
                "background": r.background,
                "iterations": r.iterations,
                "finish_reason": r.finish_reason,
                "usage": r.usage.model_dump(),
            },
        )

    async def get_task_output(
        self,
        task_id: str,
        *,
        block: bool = True,
        timeout_seconds: float | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> ToolResult:
        record = self._records.get(task_id)
        if not record:
            return ToolResult(content=f"Unknown task_id: {task_id}", is_error=True)
        if block and record.status == "running" and record.task:
            waiter = asyncio.shield(record.task)
            signal = asyncio.create_task(cancel_event.wait()) if cancel_event else None
            try:
                await asyncio.wait(
                    [waiter, signal] if signal else [waiter],
                    timeout=timeout_seconds,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if cancel_event and cancel_event.is_set():
                    raise asyncio.CancelledError
            finally:
                waiter.cancel()
                if signal:
                    signal.cancel()
                    await asyncio.gather(signal, return_exceptions=True)
        if record.status != "running":
            self.reminder_provider.acknowledge(task_id)
        return self._result(record, include_status=True)

    async def cancel_all(self, *, drain_timeout: float | None = None) -> None:
        tasks = tuple(self._background_tasks)
        for record in self._records.values():
            if record.status == "running" and record.cancel_event:
                record.cancel_event.set()
        try:
            if tasks:
                timeout = (
                    self.config.drain_timeout_seconds if drain_timeout is None else drain_timeout
                )
                await asyncio.wait(tasks, timeout=timeout)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self._background_tasks.difference_update(tasks)
            self.reminder_provider.reset_session()
            self._records.clear()

    async def aclose(self) -> None:
        await self.cancel_all()
