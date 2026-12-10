import asyncio
from contextlib import aclosing

import pytest

from treejcode.config import AgentConfig
from treejcode.session.models import ToolUseBlock
from treejcode.tools import BaseTool, ToolRegistry, ToolResult


def _call(call_id, name="Read"):
    return ToolUseBlock(id=call_id, name=name)


def test_partition_respects_serial_barriers_and_registry_overrides():
    from treejcode.core.scheduler import partition_tool_calls

    async def unused(params, ctx):
        return ToolResult(content="")

    registry = ToolRegistry()
    registry.register(BaseTool("Read", "", {}, "read", unused))
    registry.register(BaseTool("Edit", "", {}, "write", unused))
    registry.register(BaseTool("Disabled", "", {}, "read", unused), enabled=False)
    registry.register(BaseTool("SerialRead", "", {}, "read", unused, is_concurrency_safe=False))
    registry.register(BaseTool("ParallelWrite", "", {}, "write", unused, is_concurrency_safe=True))
    calls = [
        _call(str(index), name)
        for index, name in enumerate(
            [
                "Read",
                "Read",
                "Edit",
                "Read",
                "Read",
                "Disabled",
                "Unknown",
                "SerialRead",
                "ParallelWrite",
                "Read",
            ]
        )
    ]

    assert [(batch.concurrent, batch.calls) for batch in partition_tool_calls(calls, registry)] == [
        (True, tuple(calls[:2])),
        (False, (calls[2],)),
        (True, tuple(calls[3:5])),
        (False, (calls[5],)),
        (False, (calls[6],)),
        (False, (calls[7],)),
        (True, tuple(calls[8:])),
    ]


async def test_concurrent_batch_caps_active_calls_and_streams_fast_results():
    from treejcode.core._cancellation import Cancellation
    from treejcode.core.scheduler import ToolBatch, execute_tool_batches

    calls = tuple(_call(str(index)) for index in range(5))
    completed = {}
    started = asyncio.Queue()
    releases = {call.id: asyncio.Event() for call in calls}
    active = set()
    peak = 0

    async def execute(call):
        nonlocal peak
        active.add(call.id)
        peak = max(peak, len(active))
        started.put_nowait(call.id)
        await releases[call.id].wait()
        active.remove(call.id)
        return ToolResult(content=call.id)

    async with (
        Cancellation(None) as cancellation,
        aclosing(
            execute_tool_batches(
                [ToolBatch(True, calls)],
                execute=execute,
                config=AgentConfig(max_tool_concurrency=2),
                cancellation=cancellation,
                iteration=1,
                results=completed,
            )
        ) as stream,
    ):
        starts = [await anext(stream) for _ in calls]
        assert [(event.type, event.tool_use_id) for event in starts] == [
            ("tool_use_start", call.id) for call in calls
        ]
        next_result = asyncio.create_task(anext(stream))
        try:
            assert await asyncio.wait_for(started.get(), 2) == "0"
            assert await asyncio.wait_for(started.get(), 2) == "1"
            releases["1"].set()
            first = await asyncio.wait_for(next_result, 2)
            assert first.type == "tool_result"
            assert first.tool_use_id == "1"
            assert type(first.duration_ms) is int and first.duration_ms >= 0
            assert "0" not in completed
        finally:
            next_result.cancel()
            await asyncio.gather(next_result, return_exceptions=True)
        for release in releases.values():
            release.set()
        assert len([event async for event in stream]) == 4

    assert peak == 2
    assert len(completed) == 5


async def test_timeout_cancels_tool_and_returns_an_error():
    from treejcode.core._cancellation import Cancellation
    from treejcode.core.scheduler import ToolBatch, execute_tool_batches

    stopped = asyncio.Event()

    async def execute(call):
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    async with Cancellation(None) as cancellation:
        events = [
            event
            async for event in execute_tool_batches(
                [ToolBatch(False, (_call("1"),))],
                execute=execute,
                config=AgentConfig(tool_timeout_seconds=0.01),
                cancellation=cancellation,
                iteration=3,
                results={},
            )
        ]
    assert stopped.is_set()
    assert [event.type for event in events] == ["tool_use_start", "tool_result"]
    assert events[-1].is_error
    assert events[-1].content == "Tool 'Read' timed out after 0.01s."
    assert events[-1].iteration == 3


async def test_cancel_batch_keeps_finished_result_and_joins_active_tasks():
    from treejcode.core._cancellation import Cancellation, RunCancelled
    from treejcode.core.scheduler import ToolBatch, execute_tool_batches

    cancel = asyncio.Event()
    started = asyncio.Event()
    stopped = set()
    completed = {}

    async def execute(call):
        if call.id == "fast":
            await started.wait()
            return ToolResult(content="already done")
        try:
            if call.id == "slow2":
                started.set()
            await asyncio.Future()
        finally:
            stopped.add(call.id)

    async with (
        Cancellation(cancel) as cancellation,
        aclosing(
            execute_tool_batches(
                [ToolBatch(True, (_call("slow1"), _call("slow2"), _call("fast")))],
                execute=execute,
                config=AgentConfig(),
                cancellation=cancellation,
                iteration=1,
                results=completed,
            )
        ) as stream,
    ):
        for _ in range(3):
            assert (await anext(stream)).type == "tool_use_start"
        result = await asyncio.wait_for(anext(stream), 2)
        assert result.tool_use_id == "fast"
        cancel.set()
        with pytest.raises(RunCancelled):
            await asyncio.wait_for(anext(stream), 2)

    assert stopped == {"slow1", "slow2"}
    assert list(completed) == ["fast"]
    assert completed["fast"].content == "already done"
