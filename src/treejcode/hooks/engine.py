"""Per-workspace hook dispatch, rejection and background task ownership."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Literal

import httpx

from treejcode.config import HookConfig
from treejcode.security.models import SecurityConfig

from .conditions import evaluate_condition
from .executors import (
    AgentActionExecutor,
    AgentHookRunner,
    CommandActionExecutor,
    HttpActionExecutor,
    PromptActionExecutor,
)
from .loader import load_hooks
from .models import (
    AgentAction,
    CommandAction,
    HookContext,
    HookDefinition,
    HookEvent,
    HookExecutionResult,
    HookLoadResult,
    HookLoadWarning,
    HookRejection,
    HttpAction,
    PromptAction,
)
from .provider import HookReminderProvider

type HookEventCallback = Callable[[HookExecutionResult], None]
type _OnceState = dict[str, Literal["pending", "succeeded"]]

_log = logging.getLogger(__name__)


def _once_key(hook: HookDefinition) -> str:
    # Explicit ids cannot start with '@'. Synthetic ids always append, even on collision.
    return hook.id if hook.explicit_id else f"@{hook.id}"


class HookEngine:
    def __init__(
        self,
        cwd: Path,
        security_config: SecurityConfig,
        hook_config: HookConfig | None = None,
        *,
        reminder_provider: HookReminderProvider | None = None,
        agent_runner: AgentHookRunner | None = None,
        http_client: httpx.AsyncClient | None = None,
        on_execution: HookEventCallback | None = None,
    ) -> None:
        self._cwd = cwd
        self._security = security_config
        self._config = hook_config or HookConfig()
        self._reminder_provider = reminder_provider or HookReminderProvider()
        self._command = CommandActionExecutor(self._config)
        self._agent = AgentActionExecutor(agent_runner, self._config)
        self._prompt = PromptActionExecutor(self._reminder_provider)
        self._http_lock = asyncio.Lock()
        self._http_client = http_client
        self._owns_http = http_client is None
        self._http_owner: HookEngine | None = None
        self._callbacks = [on_execution] if on_execution else []
        self._hooks: tuple[HookDefinition, ...] = ()
        self._warnings: tuple[HookLoadWarning, ...] = ()
        self._once_lock = asyncio.Lock()
        self._once_state: _OnceState = {}
        self._background_tasks: set[asyncio.Task[HookExecutionResult]] = set()
        self._agent_tasks: set[asyncio.Task[HookExecutionResult]] = set()
        self._load_lock = asyncio.Lock()
        self._initialized = False

    @property
    def enabled(self) -> bool:
        return self._config.enabled

    @property
    def hooks(self) -> tuple[HookDefinition, ...]:
        return self._hooks

    @property
    def warnings(self) -> tuple[HookLoadWarning, ...]:
        return self._warnings

    @property
    def reminder_provider(self) -> HookReminderProvider:
        return self._reminder_provider

    def add_execution_listener(self, listener: HookEventCallback) -> None:
        self._callbacks.append(listener)

    async def initialize(self) -> HookLoadResult:
        async with self._load_lock:
            if self._initialized:
                return HookLoadResult(self._hooks, self._warnings)
            return await self._load()

    async def reload(self) -> HookLoadResult:
        async with self._load_lock:
            return await self._load()

    async def _load(self) -> HookLoadResult:
        result = await asyncio.to_thread(load_hooks, self._cwd, self._security, self._config)
        self._hooks, self._warnings = result.hooks, result.warnings
        self._once_state = {}
        self._initialized = True
        return result

    def fork_for_subagent(
        self, *, allowed_events: frozenset[HookEvent] = frozenset({"pre_tool_use", "post_tool_use"})
    ) -> "HookEngine":
        child = HookEngine(self._cwd, self._security, self._config, http_client=self._http_client)
        child._hooks = tuple(h for h in self._hooks if h.event in allowed_events)
        child._initialized = True
        child._agent = self._agent
        child._callbacks = self._callbacks.copy()
        child._owns_http = False
        # A first HTTP hook may run in a child. Keep lazy creation and ownership
        # on the root engine even when several child views start at once.
        child._http_owner = self._http_owner or self
        return child

    def reset_session_state(self) -> None:
        # In-flight tasks keep a reference to the previous session's reservations.
        self._once_state = {}
        self._reminder_provider.reset_session()

    async def run_pre_tool_hooks(
        self, ctx: HookContext
    ) -> tuple[HookRejection | None, tuple[HookExecutionResult, ...]]:
        return await self._dispatch("pre_tool_use", ctx)

    async def run_hooks(
        self, event: HookEvent, ctx: HookContext
    ) -> tuple[HookExecutionResult, ...]:
        _, results = await self._dispatch(event, ctx)
        return results

    async def _dispatch(
        self, event: HookEvent, ctx: HookContext
    ) -> tuple[HookRejection | None, tuple[HookExecutionResult, ...]]:
        if not self.enabled:
            return None, ()
        results = []
        state = self._once_state
        for hook in self._hooks:
            if (
                not hook.enabled
                or hook.event != event
                or not evaluate_condition(hook.condition, ctx)
            ):
                continue
            if hook.once:
                async with self._once_lock:
                    if _once_key(hook) in state:
                        continue
                    state[_once_key(hook)] = "pending"
            if hook.is_async:
                task = asyncio.create_task(self._execute(hook, ctx, state))
                self._background_tasks.add(task)
                if isinstance(hook.action, AgentAction):
                    self._agent_tasks.add(task)
                task.add_done_callback(self._finished)
                results.append(HookExecutionResult(hook.id, event, hook.action.type, "scheduled"))
                continue
            result = await self._execute(hook, ctx, state)
            results.append(result)
            if result.rejected:
                return HookRejection(hook.id, hook.name, result.reject_reason), tuple(results)
        return None, tuple(results)

    def _finished(self, task: asyncio.Task[HookExecutionResult]) -> None:
        self._background_tasks.discard(task)
        self._agent_tasks.discard(task)
        if not task.cancelled() and (error := task.exception()):
            _log.error("Background hook failed", exc_info=error)

    async def cancel_agent_tasks(self) -> None:
        """Stop session-bound agent hooks before replacing their conversation."""
        tasks = tuple(self._agent_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_owner is not None:
            return await self._http_owner._get_http_client()
        async with self._http_lock:
            if self._http_client is None:
                # TLS trust store discovery can read files synchronously.
                setup = asyncio.create_task(asyncio.to_thread(httpx.AsyncClient))
                try:
                    self._http_client = await asyncio.shield(setup)
                except asyncio.CancelledError:
                    self._http_client = await setup
                    raise
            return self._http_client

    async def _invoke(self, hook: HookDefinition, ctx: HookContext) -> HookExecutionResult:
        action = hook.action
        if isinstance(action, CommandAction):
            return await self._command.execute(hook, ctx)
        if isinstance(action, PromptAction):
            return await self._prompt.execute(hook, ctx)
        if isinstance(action, HttpAction):
            client = await self._get_http_client()
            return await HttpActionExecutor(client, self._config).execute(hook, ctx)
        return await self._agent.execute(hook, ctx)

    async def _execute(
        self, hook: HookDefinition, ctx: HookContext, state: _OnceState
    ) -> HookExecutionResult:
        action = hook.action
        succeeded = False
        try:
            try:
                if isinstance(action, PromptAction) and state is not self._once_state:
                    return HookExecutionResult(hook.id, ctx.event, action.type, "skipped")
                result = await self._invoke(hook, ctx)
            except Exception as exc:
                result = HookExecutionResult(
                    hook.id, ctx.event, action.type, "failed", error=str(exc) or type(exc).__name__
                )
            dynamic = isinstance(action, CommandAction) and action.reject_on_nonzero
            if action.reject or (dynamic and result.status != "succeeded"):
                fallback = (
                    f"Hook '{hook.id}' command failed."
                    if dynamic
                    else f"Blocked by pre_tool_use hook '{hook.id}'."
                )
                reason = result.output.strip() or result.error.strip() or fallback
                result = replace(result, status="rejected", rejected=True, reject_reason=reason)
            succeeded = result.status in ("succeeded", "rejected")
        finally:
            if hook.once:
                async with self._once_lock:
                    if succeeded:
                        state[_once_key(hook)] = "succeeded"
                    else:
                        state.pop(_once_key(hook), None)
        if not succeeded:
            _log.warning("Hook %s %s: %s", hook.id, result.status, result.error)
        for callback in self._callbacks:
            try:
                callback(result)
            except Exception:
                _log.exception("Hook execution listener failed")
        return result

    async def aclose(self) -> None:
        try:
            if self._background_tasks:
                await asyncio.wait(
                    self._background_tasks, timeout=self._config.drain_timeout_seconds
                )
        finally:
            tasks = tuple(self._background_tasks)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            if self._owns_http and self._http_client is not None:
                await self._http_client.aclose()
