"""Partition tool calls into ordered batches and stream their results."""

import asyncio
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from copy import deepcopy
from dataclasses import dataclass
from functools import partial

from treejcode.config import AgentConfig
from treejcode.core._cancellation import Cancellation, join_tasks
from treejcode.core.events import PermissionRequestEvent, ToolResultEvent, ToolUseStartEvent
from treejcode.session.models import ToolResultBlock, ToolUseBlock
from treejcode.tools import ToolRegistry, ToolResult

type ToolExecutor = Callable[[ToolUseBlock], Awaitable[ToolResult]]
type TimedExecution = Callable[[Callable[[], Awaitable[ToolResult]]], Awaitable[ToolResult]]
type ToolAuthorizer = Callable[[ToolUseBlock, TimedExecution], Awaitable[ToolResult]]
type ToolEventQueue = asyncio.Queue[PermissionRequestEvent | asyncio.Task[ToolResultEvent]]


@dataclass(frozen=True, slots=True)
class ToolBatch:
    concurrent: bool
    calls: tuple[ToolUseBlock, ...]


def partition_tool_calls(
    tool_uses: Sequence[ToolUseBlock], registry: ToolRegistry
) -> list[ToolBatch]:
    batches: list[ToolBatch] = []
    concurrent: list[ToolUseBlock] = []
    for call in tool_uses:
        tool = registry.get(call.name)
        if tool is not None and registry.is_enabled(call.name) and tool.is_concurrency_safe:
            concurrent.append(call)
            continue
        if concurrent:
            batches.append(ToolBatch(True, tuple(concurrent)))
            concurrent.clear()
        batches.append(ToolBatch(False, (call,)))
    if concurrent:
        batches.append(ToolBatch(True, tuple(concurrent)))
    return batches


async def execute_tool_batches(
    batches: Sequence[ToolBatch],
    *,
    execute: ToolExecutor | None = None,
    config: AgentConfig,
    cancellation: Cancellation,
    iteration: int,
    results: dict[str, ToolResultBlock],
    authorize: ToolAuthorizer | None = None,
    events: ToolEventQueue | None = None,
) -> AsyncGenerator[ToolUseStartEvent | ToolResultEvent | PermissionRequestEvent, None]:
    """Emit completions as they arrive and record them before delivery to the consumer."""
    semaphore = asyncio.Semaphore(config.max_tool_concurrency)
    completed: ToolEventQueue = events if events is not None else asyncio.Queue()

    async def run_tool(call: ToolUseBlock) -> ToolResultEvent:
        duration = 0

        async def execute_timed(work: Callable[[], Awaitable[ToolResult]]) -> ToolResult:
            nonlocal duration
            start = time.monotonic()
            # Delegated loops time each child tool separately. A parent deadline
            # would also expire while the child is waiting for a human decision.
            timeout = (
                None
                if call.name in ("LoadSkill", "Agent", "TeamWait")
                else config.tool_timeout_seconds
            )
            try:
                result = (
                    await work() if timeout is None else await asyncio.wait_for(work(), timeout)
                )
                # Preserve completed side effects if a post-tool hook is interrupted.
                # Normal completion replaces this with the budgeted result below.
                results[call.id] = ToolResultBlock(
                    tool_use_id=call.id, content=result.content, is_error=result.is_error
                )
                return result
            except TimeoutError:
                if timeout is None:
                    raise
                return ToolResult(
                    content=f"Tool '{call.name}' timed out after {timeout:g}s.", is_error=True
                )
            finally:
                duration = max(0, int((time.monotonic() - start) * 1000))

        if authorize is not None:
            result = await authorize(call, execute_timed)
        else:
            assert execute is not None
            result = await execute_timed(partial(execute, call))
        results[call.id] = ToolResultBlock(
            tool_use_id=call.id, content=result.content, is_error=result.is_error
        )
        return ToolResultEvent(
            tool_use_id=call.id,
            name=call.name,
            content=result.content,
            is_error=result.is_error,
            duration_ms=duration,
            iteration=iteration,
            metadata=dict(result.metadata),
        )

    async def run_concurrent(call: ToolUseBlock) -> ToolResultEvent:
        async with semaphore:
            cancellation.check()
            return await run_tool(call)

    for batch in batches:
        for call in batch.calls:
            cancellation.check()
            yield ToolUseStartEvent(
                tool_use_id=call.id, name=call.name, input=deepcopy(call.input), iteration=iteration
            )
        cancellation.check()
        run = run_concurrent if batch.concurrent else run_tool
        tasks = [asyncio.create_task(run(call)) for call in batch.calls]
        for task in tasks:
            task.add_done_callback(completed.put_nowait)
        with cancellation.cancel_tasks_on_request(tasks):
            try:
                remaining = len(tasks)
                while remaining:
                    event = await cancellation.wait(completed.get())
                    if isinstance(event, PermissionRequestEvent):
                        yield event
                    else:
                        remaining -= 1
                        yield event.result()
            finally:
                for task in tasks:
                    if not task.done() and not task.cancelling():
                        task.cancel()
                await join_tasks(*tasks)
