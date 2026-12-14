"""Async action adapters. Rejection policy belongs to the engine."""

import asyncio
import codecs
import json
import os
import signal
from contextlib import suppress
from copy import deepcopy
from dataclasses import replace
from time import monotonic
from typing import Any, Protocol

import httpx

from treejcode.config import HookConfig

from .loader import validate_url
from .models import (
    AgentAction,
    CommandAction,
    HookContext,
    HookDefinition,
    HookExecutionResult,
    HttpAction,
    PromptAction,
)
from .provider import HookReminderProvider
from .variables import build_hook_env, expand_template


class AgentHookRunner(Protocol):
    async def run(
        self, prompt: str, context: HookContext, *, timeout_seconds: float | None = None
    ) -> str: ...


class _Executor:
    def __init__(self, config: HookConfig | None = None) -> None:
        self.config = config or HookConfig()

    async def execute(self, hook: HookDefinition, ctx: HookContext) -> HookExecutionResult:
        start = monotonic()
        result = HookExecutionResult(hook.id, ctx.event, hook.action.type, "succeeded")
        timeout = getattr(hook.action, "timeout", None) or self.config.default_timeout_seconds
        try:
            result = await self._run(hook, ctx, timeout, result)
        except (TimeoutError, httpx.TimeoutException):
            result = replace(result, status="failed", error=f"Hook timed out after {timeout:g}s.")
        except Exception as exc:
            result = replace(result, status="failed", error=str(exc) or type(exc).__name__)
        return replace(result, duration_ms=int((monotonic() - start) * 1000))

    async def _run(
        self, hook: HookDefinition, ctx: HookContext, timeout: float, result: HookExecutionResult
    ) -> HookExecutionResult:
        raise NotImplementedError


async def _read_prefix(stream: asyncio.StreamReader, limit: int) -> str:
    # Drain both pipes to EOF, retaining only a bounded prefix. An incomplete
    # final code point at the cap is omitted, malformed input is replaced.
    prefix = bytearray()
    truncated = False
    while chunk := await stream.read(65536):
        remaining = limit - len(prefix)
        prefix.extend(chunk[:remaining])
        truncated |= len(chunk) > remaining
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    return decoder.decode(prefix, final=not truncated).rstrip("\r\n")


class CommandActionExecutor(_Executor):
    async def _run(
        self, hook: HookDefinition, ctx: HookContext, timeout: float, result: HookExecutionResult
    ) -> HookExecutionResult:
        action = hook.action
        assert isinstance(action, CommandAction)
        command = expand_template(action.command, ctx, escape="shell")
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=str(ctx.cwd),
            env=build_hook_env(ctx),
            start_new_session=True,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        # Keep readers alive until inherited pipes close, even during cancellation.
        assert proc.stdout is not None and proc.stderr is not None
        communication = asyncio.gather(
            _read_prefix(proc.stdout, self.config.max_output_bytes),
            _read_prefix(proc.stderr, self.config.max_output_bytes),
            proc.wait(),
        )
        try:
            out, err, _ = await asyncio.wait_for(asyncio.shield(communication), timeout)
        except (TimeoutError, asyncio.CancelledError):
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (AttributeError, OSError):
                with suppress(ProcessLookupError):
                    proc.kill()
            await proc.wait()
            await communication
            raise

        combined = "\n".join(part for part in (out, err) if part)
        output = combined.encode()[: self.config.max_output_bytes].decode(errors="ignore")
        if proc.returncode:
            return replace(
                result,
                status="failed",
                output=output,
                error=f"Command exited with code {proc.returncode}: {err or out}",
            )
        return replace(result, output=output)


class PromptActionExecutor(_Executor):
    def __init__(self, reminder_provider: HookReminderProvider) -> None:
        super().__init__()
        self.provider = reminder_provider

    async def _run(
        self, hook: HookDefinition, ctx: HookContext, timeout: float, result: HookExecutionResult
    ) -> HookExecutionResult:
        action = hook.action
        assert isinstance(action, PromptAction)
        output = expand_template(action.prompt, ctx)
        if not action.reject:
            self.provider.add_prompt(
                output,
                hook_id=hook.id,
                placement="prefix" if ctx.event == "session_start" else "suffix",
            )
        return replace(result, output=output)


def _expand_json(value: Any, ctx: HookContext) -> Any:
    if isinstance(value, str):
        return expand_template(value, ctx)
    if isinstance(value, list):
        return [_expand_json(v, ctx) for v in value]
    if isinstance(value, dict):
        return {k: _expand_json(v, ctx) for k, v in value.items()}
    return value


class HttpActionExecutor(_Executor):
    def __init__(self, client: httpx.AsyncClient, config: HookConfig | None = None) -> None:
        super().__init__(config)
        self.client = client

    async def _run(
        self, hook: HookDefinition, ctx: HookContext, timeout: float, result: HookExecutionResult
    ) -> HookExecutionResult:
        action = hook.action
        assert isinstance(action, HttpAction)
        url = expand_template(action.url, ctx)
        validate_url(url)
        headers = httpx.Headers(
            {k: expand_template(v, ctx, escape="header") for k, v in action.headers}
        )
        body = None
        if isinstance(action.body, dict | list):
            body = json.dumps(_expand_json(action.body, ctx), ensure_ascii=False).encode()
            headers.setdefault("Content-Type", "application/json")
        elif isinstance(action.body, str):
            is_json = "application/json" in headers.get(
                "content-type", ""
            ).lower() or action.body.lstrip().startswith(("{", "["))
            body = expand_template(
                action.body, ctx, escape="json_string" if is_json else "raw"
            ).encode()
        async with asyncio.timeout(timeout):
            response = await self.client.request(
                action.method, url, headers=headers, content=body, timeout=timeout
            )
        if not response.is_success:
            return replace(result, status="failed", error=f"HTTP {response.status_code}")
        return replace(result, output=response.text)


class AgentActionExecutor(_Executor):
    def __init__(
        self, agent_runner: AgentHookRunner | None, config: HookConfig | None = None
    ) -> None:
        super().__init__(config)
        self.runner = agent_runner

    async def _run(
        self, hook: HookDefinition, ctx: HookContext, timeout: float, result: HookExecutionResult
    ) -> HookExecutionResult:
        action = hook.action
        assert isinstance(action, AgentAction)
        if self.runner is None:
            return replace(
                result,
                status="skipped",
                error="Agent hook runner is not configured (available in v13.0).",
            )
        prompt = expand_template(action.prompt, ctx)
        output = await asyncio.wait_for(
            self.runner.run(prompt, deepcopy(ctx), timeout_seconds=timeout), timeout
        )
        return replace(result, output=output)
