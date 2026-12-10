"""Partition tool calls into ordered batches and stream their results."""

import asyncio
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from copy import deepcopy
from dataclasses import dataclass

from treejcode.config import AgentConfig
from treejcode.core._cancellation import Cancellation, join_tasks
from treejcode.core.events import ToolResultEvent, ToolUseStartEvent
from treejcode.session.models import ToolResultBlock, ToolUseBlock
from treejcode.tools import ToolRegistry, ToolResult

type ToolExecutor = Callable[[ToolUseBlock], Awaitable[ToolResult]]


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
    execute: ToolExecutor,
    config: AgentConfig,
    cancellation: Cancellation,
    iteration: int,
    results: dict[str, ToolResultBlock],
) -> AsyncGenerator[ToolUseStartEvent | ToolResultEvent, None]:
    """Emit completions as they arrive and record them before delivery to the consumer."""
    semaphore = asyncio.Semaphore(config.max_tool_concurrency)

    async def run_tool(call: ToolUseBlock) -> ToolResultEvent:
        start = time.monotonic()
        timeout = config.tool_timeout_seconds
        try:
            if timeout is None:
                result = await execute(call)
            else:
                result = await asyncio.wait_for(execute(call), timeout=timeout)
        except TimeoutError:
            if timeout is None:
                raise
            result = ToolResult(
                content=f"Tool '{call.name}' timed out after {timeout:g}s.", is_error=True
            )
        duration = max(0, int((time.monotonic() - start) * 1000))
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
        if not batch.concurrent:
            yield await cancellation.wait(run_tool(batch.calls[0]))
            continue

        completed: asyncio.Queue[asyncio.Task[ToolResultEvent]] = asyncio.Queue()
        tasks = [asyncio.create_task(run_concurrent(call)) for call in batch.calls]
        for task in tasks:
            task.add_done_callback(completed.put_nowait)
        with cancellation.cancel_tasks_on_request(tasks):
            try:
                for _ in tasks:
                    task = await cancellation.wait(completed.get())
                    yield task.result()
            finally:
                for task in tasks:
                    if not task.done() and not task.cancelling():
                        task.cancel()
                await join_tasks(*tasks)
