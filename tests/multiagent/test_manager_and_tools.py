import asyncio

import pytest

from treejcode.config import SubAgentConfig
from treejcode.core.prompt import PromptContext
from treejcode.multiagent import SubAgentOutcome
from treejcode.security.models import SecurityConfig
from treejcode.session.models import TokenUsage
from treejcode.tools import ToolContext, ToolRegistry


class Runner:
    def __init__(self):
        self.start = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = []

    async def run_spec(self, spec, *, cancel_event=None):
        self.calls.append(spec)
        self.start.set()
        if spec.prompt == "fail":
            raise RuntimeError("fixture error")
        await self.release.wait()
        return SubAgentOutcome(
            spec.task_id,
            spec.agent_type,
            spec.description,
            "completed",
            "result <&>",
            "completed",
            2,
            TokenUsage(input_tokens=7),
        )


async def test_background(tmp_path):
    from treejcode.multiagent import SubAgentManager

    events, usage = [], []
    runner = Runner()
    manager = SubAgentManager(
        tmp_path,
        SecurityConfig(global_config_dir=tmp_path / "config"),
        SubAgentConfig(max_background_tasks=1, fast_model="short", max_turns_limit=4),
        runner,
        on_event=events.append,
        on_usage=usage.append,
    )
    await manager.initialize()
    params = dict(
        subagent_type="explore", description="find tests", prompt="go", run_in_background=True
    )
    receipt = await manager.invoke(params)
    tid = receipt.metadata["task_id"]
    assert tid in receipt.content and manager.running_count == 1
    assert (await manager.invoke(params)).is_error
    assert (await manager.get_task_output("unknown")).is_error
    assert (await manager.get_task_output(tid, block=False)).metadata["status"] == "running"
    assert (await manager.get_task_output(tid, timeout_seconds=0)).metadata["status"] == "running"
    cancel = asyncio.Event()
    wait = asyncio.create_task(manager.get_task_output(tid, cancel_event=cancel))
    await runner.start.wait()
    cancel.set()
    with pytest.raises(asyncio.CancelledError):
        await wait
    assert runner.calls[0].max_turns == 4 and runner.calls[0].model_override == "short"
    runner.release.set()
    await manager.list_records()[0].task
    assert [e.status for e in events] == ["started", "completed"] and usage == [
        TokenUsage(input_tokens=7)
    ]
    provider = manager.reminder_provider
    context = PromptContext(tmp_path, "default", "plan.md", 1, ("Agent",))
    catalog, notification = provider.get_reminders(context)
    assert catalog.placement == "prefix" and "Explore" in catalog.content
    assert notification.placement == "suffix" and "result &lt;&amp;&gt;" in notification.content
    output = await manager.get_task_output(tid)
    assert "result <&>" in output.content and provider.pending_count == 0
    assert (await manager.invoke({**params, "prompt": "fail", "run_in_background": False})).is_error
    assert events[-1].status == "failed"
    runner.release.clear()
    await manager.invoke(params)
    await manager.cancel_all(drain_timeout=0)
    assert not manager.running_count and not provider.pending_count
    assert events[-1].status == "cancelled"


async def test_tools(tmp_path):
    from treejcode.multiagent import SubAgentManager
    from treejcode.multiagent.tool import AgentTool, TaskOutputTool

    runner = Runner()
    runner.release.set()
    manager = SubAgentManager(
        tmp_path, SecurityConfig(global_config_dir=tmp_path / "g"), SubAgentConfig(), runner
    )
    await manager.initialize()
    registry = ToolRegistry()
    ctx = ToolContext(tmp_path)
    for tool in [AgentTool(manager), TaskOutputTool(manager)]:
        registry.register(tool)
        assert tool.is_concurrency_safe and tool.category == "read"
        assert (await registry.execute(tool.name, {}, ctx)).is_error
    params = {"prompt": "go", "description": "sample", "subagent_type": "Plan"}
    for extra in [
        {"max_turns": 0},
        {"prompt": " "},
        {"subagent_type": "missing"},
        {"unexpected": True},
    ]:
        assert (await registry.execute("Agent", {**params, **extra}, ctx)).is_error
    error = await registry.execute("Agent", {**params, "isolation": "worktree"}, ctx)
    assert error.is_error and "Worktree" in error.content
    result = await registry.execute("Agent", params, ctx)
    assert result.content == "result <&>" and result.metadata["usage"]["input_tokens"] == 7
    assert (
        await registry.execute("TaskOutput", {"task_id": result.metadata["task_id"]}, ctx)
    ).metadata["status"] == "completed"


async def test_listener_failure_never_strands_background_record(tmp_path):
    from treejcode.multiagent.manager import SubAgentManager

    def broken_listener(event):
        raise RuntimeError("disconnected listener")

    runner = Runner()
    runner.release.set()
    manager = SubAgentManager(
        tmp_path,
        SecurityConfig(global_config_dir=tmp_path / "g"),
        SubAgentConfig(),
        runner,
        on_event=broken_listener,
    )
    await manager.initialize()
    receipt = await manager.invoke(
        dict(subagent_type="Plan", prompt="go", description="test", run_in_background=True)
    )
    result = await manager.get_task_output(receipt.metadata["task_id"])
    assert result.metadata["status"] == "completed" and not manager.running_count
    await manager.aclose()
