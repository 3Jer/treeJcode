from __future__ import annotations

import asyncio
from contextlib import aclosing
from typing import TYPE_CHECKING, Any, Protocol
from uuid import uuid4

from treejcode.config import SubAgentConfig
from treejcode.core.events import AgentErrorEvent, LoopCompleteEvent
from treejcode.hooks import HookContext
from treejcode.session.models import TokenUsage

from .filters import HOOK_AGENT_ALLOWED_TOOLS
from .models import SubAgentOutcome, SubAgentSpawnSpec

if TYPE_CHECKING:
    from .team.models import TeammateSpawnSpec


class PersistentAgentSession(Protocol):
    @property
    def total_usage(self) -> TokenUsage: ...

    async def run_turn(
        self, prompt: str, *, cancel_event: asyncio.Event | None = None
    ) -> SubAgentOutcome: ...

    async def aclose(self) -> None: ...


class PersistentAgentRunner(Protocol):
    def create_teammate_session(self, spec: TeammateSpawnSpec) -> PersistentAgentSession: ...


class ChildAgentRunner(Protocol):
    async def run_spec(
        self, spec: SubAgentSpawnSpec, *, cancel_event: asyncio.Event | None = None
    ) -> SubAgentOutcome: ...


async def run_child_loop_to_completion(
    child: Any, spec: SubAgentSpawnSpec, *, cancel_event: asyncio.Event | None = None
) -> SubAgentOutcome:
    try:
        return await _run_turn(
            child,
            spec.prompt,
            spec.task_id,
            spec.agent_type,
            spec.description,
            cancel_event,
            spec.context_mode == "fork",
        )
    finally:
        try:
            if manager := getattr(child, "subagent_manager", None):
                await manager.aclose()
        finally:
            if hooks := getattr(child, "hook_engine", None):
                await hooks.aclose()


class PersistentLoopSession:
    """Borrow the parent's client and retain the child conversation until stop."""

    def __init__(self, child: Any, spec: TeammateSpawnSpec) -> None:
        self._child = child
        self._spec = spec

    @property
    def total_usage(self) -> TokenUsage:
        return self._child.conversation.total_usage

    async def run_turn(
        self, prompt: str, *, cancel_event: asyncio.Event | None = None
    ) -> SubAgentOutcome:
        return await _run_turn(
            self._child,
            prompt,
            self._spec.member_name,
            self._spec.agent_type,
            self._spec.team_name,
            cancel_event,
            False,
        )

    async def aclose(self) -> None:
        if hooks := self._child.hook_engine:
            await hooks.aclose()


async def _run_turn(
    child: Any,
    prompt: str,
    task_id: str,
    agent_type: str,
    description: str,
    cancel_event: asyncio.Event | None,
    fork: bool,
) -> SubAgentOutcome:
    error = "Child loop ended without a completion event."
    terminal = None
    async with aclosing(
        child.run(prompt, cancel_event=cancel_event, use_pending_turn=fork)
    ) as events:
        async for event in events:
            if isinstance(event, AgentErrorEvent):
                error = event.message
            elif isinstance(event, LoopCompleteEvent):
                terminal = event
    if terminal is None:
        raise RuntimeError(error)
    reason = terminal.finish_reason
    text = terminal.final_text
    if reason == "cancelled":
        status = "cancelled"
    elif reason == "error" and not text:
        status = "failed"
    else:
        status = "completed"
        text = text or "[Subagent completed with no text output]"
    return SubAgentOutcome(
        task_id,
        agent_type,
        description,
        status,
        text,
        reason,
        terminal.iterations,
        terminal.total_usage,
        error if status == "failed" else "",
    )


class SubAgentHookRunner:
    def __init__(self, runner: ChildAgentRunner, config: SubAgentConfig) -> None:
        self._runner = runner
        self._config = config

    async def run(
        self, prompt: str, context: HookContext, *, timeout_seconds: float | None = None
    ) -> str:
        system = (
            "Verify the requested condition using read-only tools. Report concise evidence.\n"
            f"event={context.event} tool_name={context.tool_name} "
            f"file_path={context.file_path} cwd={context.cwd}"
        )
        spec = SubAgentSpawnSpec(
            f"sa_{uuid4().hex[:12]}",
            "hook_agent",
            "Verify hook condition",
            prompt,
            "fresh",
            "hook_agent",
            1,
            False,
            self._config.hook_agent_max_iterations,
            "dontAsk",
            None,
            system,
            HOOK_AGENT_ALLOWED_TOOLS,
            enable_hooks=False,
        )
        cancel = asyncio.Event()
        try:
            async with asyncio.timeout(timeout_seconds):
                outcome = await self._runner.run_spec(spec, cancel_event=cancel)
        except (TimeoutError, asyncio.CancelledError):
            cancel.set()
            raise
        if outcome.status == "failed":
            raise RuntimeError(outcome.error or "Hook agent failed.")
        return outcome.final_text
