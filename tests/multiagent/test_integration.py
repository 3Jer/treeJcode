import asyncio

import pytest

from treejcode.config import SecurityConfig, SessionConfig, SubAgentConfig
from treejcode.core import AgentLoop, EnvironmentContext
from treejcode.llm.base import MessageDoneEvent, TextDeltaEvent, ToolUseEvent, UsageEvent
from treejcode.llm.fake import FakeLLMClient
from treejcode.session import SessionManager
from treejcode.session.manager import ConversationManager
from treejcode.session.models import TokenUsage
from treejcode.tools import ToolContext, ToolRegistry, setup_default_tools


def answer(text):
    return [
        TextDeltaEvent(delta=text),
        UsageEvent(usage=TokenUsage(input_tokens=2)),
        MessageDoneEvent(),
    ]


def calls(*items):
    return [
        *(
            ToolUseEvent(id=str(i), name=n, input=p, block_index=i)
            for i, (n, p) in enumerate(items)
        ),
        MessageDoneEvent(stop_reason="tool_use"),
    ]


def delegate(name=None, **kw):
    params = dict(prompt="child task", description="inspect code", **kw)
    if name:
        params["subagent_type"] = name
    return "Agent", params


def create(path, client, **kwargs):
    return AgentLoop(
        client,
        ConversationManager(),
        setup_default_tools(ToolRegistry()),
        ToolContext(path),
        environment=EnvironmentContext(path, "test", "2026-12-15"),
        security_config=SecurityConfig(global_config_dir=path / "g", sandbox_mode="off"),
        **kwargs,
    )


async def collect(agent, **kwargs):
    return [event async for event in agent.run("parent", **kwargs)]


class RoutedFake(FakeLLMClient):
    """Choose a script by request content, independent of concurrent scheduling."""

    def __init__(self, route):
        super().__init__()
        self.route = route

    def stream_chat(self, **kw):
        self._responses.append(self.route(kw["messages"]))
        return super().stream_chat(**kw)


async def test_fork_cache(tmp_path):
    release = asyncio.Event()

    async def fork_turn():
        await release.wait()
        for event in calls(delegate(), delegate("Explore")):
            yield event

    def route(messages):
        if messages[0].text_content() == "child task":
            return answer("leaf")
        if "<fork_boilerplate>" in messages[-1].text_content():
            return fork_turn()
        if len(messages) == 1:
            return calls(
                delegate(model="ignore", run_in_background=False), ("Glob", {"pattern": "*.py"})
            )
        return answer("ok")

    client = RoutedFake(route)
    notices = []
    agent = create(
        tmp_path,
        client,
        model_override="parent-model",
        on_background_event=notices.append,
        subagent_config=SubAgentConfig(fast_model="small"),
    )
    with pytest.raises(ValueError, match="pending user"):
        await collect(agent, use_pending_turn=True)
    async with asyncio.timeout(5):
        assert (await collect(agent))[-1].final_text == "ok"
        manager = agent.subagent_manager
        (record,) = manager.list_records()
        assert record.background and record.status == "running"
        release.set()
        await record.task
    parent = client.requests[0]
    child = next(
        r for r in client.requests if "<fork_boilerplate>" in r.messages[-1].text_content()
    )
    assert child.system_prompt == parent.system_prompt and child.tools == tuple(
        t for t in parent.tools if t["name"] != "TeamCreate"
    )
    assert "Agent" in {t["name"] for t in child.tools}
    assert child.model == parent.model == "parent-model"
    assert (
        child.messages[:-2] == parent.messages
        and child.messages[-2] == agent.conversation.messages[1]
    )
    assert len(child.messages[-1].content) == 3
    leaf = next(r for r in client.requests if r.model == "small")
    assert {t["name"] for t in leaf.tools} == {"Glob", "ReadFile", "Grep"}
    assert len(leaf.messages) == 1
    first, second = client.requests[-1].messages[-1].content
    assert first.is_error and "another forked" in first.content and second.content == "leaf"
    assert agent.conversation.total_usage.input_tokens == 6
    assert notices[-1].status == "completed" and notices[-1].task_id == record.task_id
    await collect(agent)
    assert "<task-notification>" in client.requests[-1].messages[-1].text_content()
    await collect(agent)
    assert "<task-notification>" not in client.requests[-1].messages[-1].text_content()
    assert not client.closed
    await agent.aclose()


async def test_parallel_explore_and_plan(tmp_path):
    barrier = asyncio.Barrier(2)

    async def together():
        await barrier.wait()
        for event in answer("found"):
            yield event

    client = FakeLLMClient(
        [
            calls(delegate("Explore"), delegate("Explore")),
            together(),
            together(),
            answer("ok"),
            calls(delegate("general-purpose")),
            answer("plan"),
            answer("done"),
        ]
    )
    agent = create(tmp_path, client)
    async with asyncio.timeout(4):
        assert (await collect(agent))[-1].final_text == "ok"
    assert [b.content for b in agent.conversation.messages[2].content] == ["found", "found"]
    assert all(request.model is None for request in client.requests)
    agent.enter_plan_mode()
    await collect(agent)
    request = client.requests[-2]
    assert {t["name"] for t in request.tools} == {"Glob", "ReadFile", "Grep"}
    assert "Plan Mode" in request.messages[-1].text_content()
    await agent.aclose()


@pytest.mark.parametrize("operation", ["new", "resume", "close"])
async def test_session_cleanup(tmp_path, operation):
    entered, closed = asyncio.Event(), asyncio.Event()

    async def wait():
        try:
            entered.set()
            await asyncio.Event().wait()
            yield MessageDoneEvent()
        finally:
            assert not client.closed
            closed.set()

    client = FakeLLMClient([wait()])
    sessions = SessionManager(
        tmp_path, SecurityConfig(global_config_dir=tmp_path / "g"), SessionConfig()
    )
    active = await sessions.create_session()
    agent = create(tmp_path, client, session_manager=sessions)
    await agent.initialize_session()
    manager = agent.subagent_manager
    async with asyncio.timeout(5):
        await manager.invoke(delegate("Explore", run_in_background=True)[1])
        await entered.wait()
        (record,) = manager.list_records()
        assert (await agent.get_status_snapshot()).running_subagents_count == 1
        with pytest.raises(RuntimeError, match="sandbox"):
            await agent.set_sandbox_mode("off")
        if operation == "new":
            await agent.new_session()
        elif operation == "resume":
            await agent.resume_session(active.session_id)
        else:
            await agent.aclose()
    assert closed.is_set() and record.task.done() and not manager.running_count
    assert not manager.reminder_provider.pending_count
    assert (await manager.get_task_output(record.task_id)).is_error
    await agent.aclose()


async def test_background_never_approves(tmp_path):
    requests = []

    class Approver:
        async def request_approval(self, request):
            requests.append(request)
            return "allow_once"

    write = calls(("WriteFile", {"path": "x", "content": "x"}))
    client = FakeLLMClient([write, answer("blocked"), write, answer("done")])
    agent = create(tmp_path, client, approval_handler=Approver())
    await agent.initialize_session()
    manager = agent.subagent_manager
    tools = setup_default_tools(ToolRegistry())
    receipt = await manager.invoke(
        delegate("general-purpose", run_in_background=True)[1], parent_tools=tools
    )
    await manager.get_task_output(receipt.metadata["task_id"])
    assert not requests and not (tmp_path / "x").exists()
    assert client.requests[-1].messages[-1].content[0].is_error
    await manager.invoke(delegate("general-purpose")[1], parent_tools=tools)
    assert len(requests) == 1 and (tmp_path / "x").exists()
    await agent.aclose()


async def test_completion_during_stream_is_delivered_only_next_turn(tmp_path):
    async def pending():
        await agent.subagent_manager.invoke(delegate("Plan", run_in_background=True)[1])
        await agent.subagent_manager.list_records()[0].task
        for event in answer("parent"):
            yield event

    client = FakeLLMClient([pending(), answer("report"), answer("seen"), answer("done")])
    agent = create(tmp_path, client)
    for _ in range(3):
        await collect(agent)
    assert ["<task-notification>" in r.messages[-1].text_content() for r in client.requests] == [
        False,
        False,
        True,
        False,
    ]
    await agent.aclose()


async def test_other_loop_cannot_enable_delegation_in_disabled_loop(tmp_path):
    registry = ToolRegistry()
    client = FakeLLMClient([calls(delegate("Plan")), answer("ok")])
    security = SecurityConfig(global_config_dir=tmp_path / "g", sandbox_mode="off")
    disabled = AgentLoop(
        client,
        ConversationManager(),
        registry,
        ToolContext(tmp_path),
        enable_skills=False,
        enable_subagents=False,
        enable_teams=False,
        security_config=security,
    )
    other = AgentLoop(
        FakeLLMClient(),
        ConversationManager(),
        registry,
        ToolContext(tmp_path),
        security_config=security,
    )
    await other.initialize_session()
    await collect(disabled)
    assert not client.requests[0].tools
    assert client.requests[1].messages[-1].content[0].is_error
    assert not other.subagent_manager.list_records()
    await disabled.aclose()
    await other.aclose()


async def test_failed_request_does_not_lose_pending_notification(tmp_path):
    from treejcode.llm.base import ErrorEvent

    client = FakeLLMClient([answer("report"), [ErrorEvent(message="offline")], answer("seen")])
    agent = create(tmp_path, client)
    await agent.initialize_session()
    manager = agent.subagent_manager
    await manager.invoke(delegate("Explore", run_in_background=True)[1])
    await manager.list_records()[0].task
    assert (await collect(agent))[-1].finish_reason == "error"
    await collect(agent)
    assert "<task-notification>" in client.requests[-1].messages[-1].text_content()
    assert not manager.reminder_provider.pending_count
    await agent.aclose()


async def test_two_foreground_children_share_one_approval_queue(tmp_path, monkeypatch):
    from treejcode.security.middleware import PermissionMiddleware

    write = calls(("WriteFile", {"path": "x", "content": "draft"}))
    client = FakeLLMClient(
        [
            calls(delegate("general-purpose"), delegate("general-purpose")),
            write,
            write,
            answer("denied"),
            answer("denied"),
            answer("ok"),
        ]
    )
    agent = create(tmp_path, client, interactive_permissions=True)
    # Hold both children at the first policy check. The second evaluation
    # happens synchronously under the approval lock, before sending the prompt.
    ready = asyncio.Barrier(2)
    checked = {}
    original = PermissionMiddleware._evaluate

    async def evaluate(self, tool, params, ctx):
        if tool.name != "WriteFile":
            return await original(self, tool, params, ctx)
        if self not in checked:
            checked[self] = await original(self, tool, params, ctx)
            await ready.wait()
        return checked[self]

    monkeypatch.setattr(PermissionMiddleware, "_evaluate", evaluate)
    approvals = []
    async with asyncio.timeout(5):
        async for event in agent.run("parent"):
            if event.type == "permission_request":
                approvals.append(event.request_id)
                assert list(agent._pending_permissions) == [event.request_id]
                assert agent.respond_permission(event.request_id, "deny")
    assert len(set(approvals)) == 2 and not (tmp_path / "x").exists()
    await agent.aclose()


@pytest.mark.parametrize("parent_mode", ["default", "dontAsk"])
async def test_project_agent_cannot_self_authorize_edits(tmp_path, parent_mode):
    directory = tmp_path / ".treejcode" / "agents"
    directory.mkdir(parents=True)
    (directory / "writer.md").write_text(
        "---\nname: Writer\ndescription: write\npermissionMode: acceptEdits\n"
        "---\nWrite requested file."
    )
    client = FakeLLMClient(
        [calls(("WriteFile", {"path": "x", "content": "draft"})), answer("done")]
    )
    agent = create(tmp_path, client)
    await agent.initialize_session()
    manager = agent.subagent_manager
    result = await manager.invoke(
        delegate("Writer", run_in_background=True)[1],
        parent_tools=setup_default_tools(ToolRegistry()),
        parent_mode=parent_mode,
    )
    await manager.get_task_output(result.metadata["task_id"])
    assert not (tmp_path / "x").exists()
    assert client.requests[-1].messages[-1].content[0].is_error
    await agent.aclose()


async def test_cancel_shutdown_still_closes_borrowed_services(tmp_path):
    entered = asyncio.Event()

    async def waiting():
        entered.set()
        await asyncio.Event().wait()
        yield MessageDoneEvent()

    client = FakeLLMClient([waiting()])
    agent = create(tmp_path, client)
    await agent.initialize_session()
    manager = agent.subagent_manager
    async with asyncio.timeout(3):
        await manager.invoke(delegate("Plan", run_in_background=True)[1])
        await entered.wait()
        (record,) = manager.list_records()
        closing = asyncio.create_task(agent.aclose())
        await record.cancel_event.wait()
        closing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await closing
        assert client.closed and record.task.done() and not manager.running_count


async def test_agent_approval_wait_excluded_from_child_tool_timeout(tmp_path):
    from treejcode.config import AgentConfig

    client = FakeLLMClient(
        [
            calls(delegate("general-purpose")),
            calls(("WriteFile", {"path": "x", "content": "x"})),
            answer("denied"),
            answer("ok"),
        ]
    )
    agent = create(
        tmp_path,
        client,
        config=AgentConfig(tool_timeout_seconds=0.15),
        interactive_permissions=True,
    )
    async for event in agent.run("parent"):
        if event.type == "permission_request":
            await asyncio.sleep(0.2)
            assert agent.respond_permission(event.request_id, "deny")
    assert len(client.requests) == 4 and not (tmp_path / "x").exists()
    await agent.aclose()
