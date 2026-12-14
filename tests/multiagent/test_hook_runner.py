import asyncio

import httpx
import pytest
import yaml

from treejcode.config import SecurityConfig, SubAgentConfig
from treejcode.hooks import HookContext, HookEngine
from treejcode.llm.fake import FakeLLMClient

from .test_integration import answer, calls, collect, create, delegate


def hooks(path, entries):
    directory = path / ".treejcode"
    directory.mkdir()
    (directory / "config.yaml").write_text(yaml.safe_dump({"hooks": entries}))


async def test_auto_runner(tmp_path):
    hooks(
        tmp_path,
        [
            {
                "event": "pre_tool_use",
                "action": {"type": "agent", "prompt": "verify", "reject": True},
            }
        ],
    )
    read = calls(("ReadFile", {"path": "missing"}))
    client = FakeLLMClient([read, read, answer("blocked"), answer("ok")])
    agent = create(tmp_path, client)
    events = await collect(agent)
    assert len(client.requests) == 4
    child = client.requests[1]
    assert {t["name"] for t in child.tools} == {"Glob", "ReadFile", "Grep"}
    assert "pre_tool_use" in child.system_prompt and "missing" in child.system_prompt
    assert "blocked" in agent.conversation.messages[2].content[0].content
    assert any(e.type == "hook_execution" and e.status == "rejected" for e in events)
    await agent.aclose()


async def test_view_and_once(tmp_path):
    hooks(
        tmp_path,
        [
            {"event": e, "once": True, "action": {"type": "prompt", "prompt": e}}
            for e in ["session_start", "shutdown", "pre_tool_use", "post_tool_use"]
        ],
    )
    events = []
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200))
    ) as client:
        engine = HookEngine(
            tmp_path,
            SecurityConfig(global_config_dir=tmp_path / "g"),
            http_client=client,
            on_execution=events.append,
        )
        await engine.initialize()
        view = engine.fork_for_subagent()
        assert await view._get_http_client() is client
        assert {h.event for h in view.hooks} == {"pre_tool_use", "post_tool_use"}
        agent = create(
            tmp_path,
            FakeLLMClient(
                [
                    calls(delegate("Explore")),
                    calls(("Glob", {"pattern": "*"})),
                    answer("ok"),
                    answer("done"),
                ]
            ),
            hook_engine=engine,
        )
        await collect(agent)
        assert [e.event for e in events].count("pre_tool_use") == 2
        assert [e.event for e in events].count("post_tool_use") == 2
        assert [e.event for e in events].count("session_start") == 1
        await view.run_pre_tool_hooks(HookContext("pre_tool_use", tmp_path))
        assert (
            view.reminder_provider.pending_count == 1
            and engine.reminder_provider.pending_count == 0
        )
        await view.aclose()
        assert not client.is_closed
        await agent.aclose()
        assert [e.event for e in events].count("shutdown") == 1


async def test_hook_timeout_and_failure(tmp_path):
    from treejcode.multiagent import SubAgentOutcome
    from treejcode.multiagent.runner import SubAgentHookRunner
    from treejcode.session.models import TokenUsage

    class Block:
        async def run_spec(self, spec, *, cancel_event):
            self.cancel = cancel_event
            assert (
                not spec.enable_hooks and spec.max_turns == 5 and spec.permission_mode == "dontAsk"
            )
            if spec.prompt == "error":
                return SubAgentOutcome(
                    "id", "hook_agent", "", "failed", "", "error", 0, TokenUsage(), "bad"
                )
            await asyncio.Event().wait()

    runner = Block()
    hook = SubAgentHookRunner(runner, SubAgentConfig())
    ctx = HookContext("pre_tool_use", tmp_path)
    with pytest.raises(TimeoutError):
        await hook.run("wait", ctx, timeout_seconds=0)
    assert runner.cancel.is_set()
    with pytest.raises(RuntimeError, match="bad"):
        await hook.run("error", ctx)


async def test_async_agent_hook_stops_before_session_switch(tmp_path):
    hooks(
        tmp_path,
        [{"event": "turn_end", "async": True, "action": {"type": "agent", "prompt": "verify"}}],
    )
    started, closed = asyncio.Event(), asyncio.Event()

    async def running():
        try:
            started.set()
            await asyncio.Event().wait()
            yield answer("never")[0]
        finally:
            closed.set()

    agent = create(tmp_path, FakeLLMClient([answer("ok"), running()]))
    try:
        async with asyncio.timeout(3):
            await collect(agent)
            await started.wait()
            await agent.new_session()
            assert closed.is_set()
            assert agent.conversation.total_usage.total_tokens == 0
    finally:
        for task in tuple(agent.hook_engine._background_tasks):
            task.cancel()
        await agent.aclose()
