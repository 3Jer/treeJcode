import asyncio

import pytest

from treejcode.config import AgentConfig, SessionConfig, SkillConfig
from treejcode.core import AgentLoop
from treejcode.core.prompt import EnvironmentContext
from treejcode.llm.base import (
    ErrorEvent,
    MessageDoneEvent,
    TextDeltaEvent,
    ToolUseEvent,
    UsageEvent,
)
from treejcode.llm.fake import FakeLLMClient
from treejcode.session import SessionManager
from treejcode.session.manager import ConversationManager
from treejcode.session.models import TokenUsage
from treejcode.tools import ToolContext, ToolRegistry, setup_default_tools


def tools(*calls):
    return [
        *[
            ToolUseEvent(id=str(i), name=name, input=params, block_index=i)
            for i, (name, params) in enumerate(calls)
        ],
        MessageDoneEvent(stop_reason="tool_use"),
    ]


def answer(text="done"):
    return [
        TextDeltaEvent(delta=text),
        UsageEvent(usage=TokenUsage(input_tokens=5)),
        MessageDoneEvent(),
    ]


def names(request):
    return {t["name"] for t in request.tools or ()}


def make(tmp_path, security, scripts, **kwargs):
    client = FakeLLMClient(scripts)
    registry = setup_default_tools(ToolRegistry())
    agent = AgentLoop(
        client,
        ConversationManager(),
        registry,
        ToolContext(tmp_path),
        security_config=security.model_copy(update={"sandbox_mode": "off"}),
        environment=EnvironmentContext(tmp_path, "test", "2026-12-13"),
        **kwargs,
    )
    return agent, client, registry


async def collect(stream):
    return [e async for e in stream]


WRITE = ("WriteFile", {"path": "proof", "content": "saved"})


async def test_inline(tmp_path, security, skill_file):
    skill_file("first", options="allowedTools: [LoadSkill, 'Read*']\nmodel: ignored")
    skill_file("second", options="allowedTools: [ReadFile, WriteFile]")
    agent, client, registry = make(
        tmp_path,
        security,
        [
            tools(("LoadSkill", {"name": "first"}), ("LoadSkill", {"name": "second"}), WRITE),
            answer(),
            answer(),
            answer(),
        ],
        config=AgentConfig(mode="acceptEdits"),
    )
    events = await collect(agent.run("main history"))
    assert not registry.get("LoadSkill").is_concurrency_safe
    assert "first: demo" in client.requests[0].messages[0].text_content()
    assert "private SOP" not in client.requests[0].messages[0].text_content()
    assert names(client.requests[1]) == {"ReadFile"}
    assert not (tmp_path / "proof").exists()
    assert any(
        e.type == "tool_result" and e.is_error and "not allowed" in e.content for e in events
    )
    assert agent._skill_tracker.recent_names() == ("second", "first")
    await collect(agent.run_skill("first", "details"))
    request = client.requests[2]
    assert "main history" in request.messages[0].text_content()
    assert "补充关注点：details" in request.messages[-1].text_content()
    assert request.model is None and names(request) == {"LoadSkill", "ReadFile"}
    await collect(agent.run("next"))
    assert "WriteFile" in names(client.requests[3])


async def test_inline_keeps_permissions(tmp_path, security, skill_file):
    skill_file("write", options="allowedTools: [WriteFile]")
    agent, _, _ = make(tmp_path, security, [tools(WRITE), answer()])
    events = await collect(agent.run_skill("write"))
    assert any(e.type == "tool_result" and "Permission denied" in e.content for e in events)
    assert not (tmp_path / "proof").exists()


@pytest.mark.parametrize("implicit", [True, False])
async def test_fork(tmp_path, security, skill_file, implicit):
    skill_file("check", options="mode: fork\nmodel: smaller\nallowedTools: [WriteFile, LoadSkill]")
    scripts = [answer("before")]
    load = tools(("LoadSkill", {"name": "check", "args": "focus"}))
    if implicit:
        scripts.append(load)
    scripts.extend(
        [tools(WRITE, ("LoadSkill", {"name": "check"})), answer("report"), answer("next")]
    )
    agent, client, registry = make(tmp_path, security, scripts, interactive_permissions=True)
    await collect(agent.run("secret"))
    stream = agent.run("ask") if implicit else agent.run_skill("check", "focus")
    events = []
    async for event in stream:
        events.append(event)
        if event.type == "permission_request":
            assert agent.respond_permission(event.request_id, "allow_once")
    assert (tmp_path / "proof").read_text() == "saved"
    assert sum(e.type == "loop_complete" for e in events) == 1
    assert registry.is_enabled("LoadSkill") and not client.closed
    first, second = [req for req in client.requests if req.model == "smaller"]
    assert len(first.messages) == 1 and "focus" in first.messages[0].text_content()
    assert "secret" not in first.messages[0].text_content()
    assert names(first) == {"WriteFile"}
    assert second.messages[-1].content[1].is_error
    assert not agent._skill_tracker.recent_names()
    history = agent.conversation.messages
    if implicit:
        assert history[-2].content[0].content == "report"
        assert events[-1].total_usage.input_tokens == 15
    else:
        assert [m.text_content() for m in history] == ["secret", "before", "/check focus", "report"]
        assert events[-1].total_usage.input_tokens == 10
        await collect(agent.run("follow"))
    assert "LoadSkill" in names(client.requests[-1]) and client.requests[-1].model is None


@pytest.mark.parametrize("implicit", [True, False])
async def test_cancel_fork(tmp_path, security, skill_file, implicit):
    skill_file("cancel", options="mode: fork")
    scripts = [tools(WRITE)]
    if implicit:
        scripts.insert(0, tools(("LoadSkill", {"name": "cancel"})))
    agent, client, _ = make(tmp_path, security, scripts, interactive_permissions=True)
    cancel = asyncio.Event()
    stream = (
        agent.run("ask", cancel_event=cancel)
        if implicit
        else agent.run_skill("cancel", cancel_event=cancel)
    )
    async with asyncio.timeout(5):
        async for event in stream:
            if event.type == "permission_request":
                cancel.set()
    assert event.finish_reason == "cancelled"
    assert "private SOP" in client.requests[-1].messages[0].text_content()
    assert "LoadSkill" not in names(client.requests[-1])
    assert not (tmp_path / "proof").exists()
    assert not agent.is_running and not agent._pending_permissions
    if not implicit:
        assert agent.conversation.messages == ()


async def test_limit_and_failure(tmp_path, security, skill_file):
    skill_file("limited", options="mode: fork\nallowedTools: []")
    agent, client, _ = make(
        tmp_path,
        security,
        [
            tools(WRITE),
            tools(("LoadSkill", {"name": "limited"})),
            [ErrorEvent(message="unavailable")],
            answer(),
        ],
        skill_config=SkillConfig(fork_max_iterations=1),
    )
    events = await collect(agent.run_skill("limited"))
    assert events[-1].finish_reason == "max_iterations" and client.requests[0].tools is None
    events = await collect(agent.run("ask"))
    assert any(
        e.type == "tool_result" and e.is_error and "unavailable" in e.content for e in events
    )


async def test_session_reset(tmp_path, security):
    manager = SessionManager(tmp_path, security, SessionConfig())
    agent, _, _ = make(
        tmp_path, security, [answer("report"), answer(), answer()], session_manager=manager
    )
    sid = await agent.new_session()
    await collect(agent.run_skill("review", "notes"))
    _, recovered = await manager.resume_session(sid)
    assert [m.text_content() for m in recovered.messages] == ["/review notes", "report"]
    assert recovered.total_usage.input_tokens == 5
    await collect(agent.run_skill("commit"))
    assert agent._skill_tracker.recent_names() == ("commit",)
    await agent.new_session()
    assert not agent._skill_tracker.recent_names()
    await collect(agent.run_skill("commit"))
    await agent.resume_session(sid)
    assert not agent._skill_tracker.recent_names()


async def test_disabled(tmp_path, security):
    agent, client, _ = make(tmp_path, security, [answer()], skill_config=SkillConfig(enabled=False))
    await collect(agent.run("only"))
    assert agent.skill_manager is None and "LoadSkill" not in names(client.requests[0])


async def test_shared_registry_does_not_share_skill_callbacks(tmp_path, security, skill_file):
    first, _, registry = make(tmp_path, security, [])
    skill_file("local", body="first workspace")
    second_dir = tmp_path / "second"
    skill_file(
        "local",
        root=second_dir / ".treejcode/skills",
        body="second workspace",
        options="allowedTools: []",
    )
    client = FakeLLMClient([tools(("LoadSkill", {"name": "local"}), WRITE), answer(), answer()])

    def build(enabled):
        return AgentLoop(
            client,
            ConversationManager(),
            registry,
            ToolContext(second_dir),
            config=AgentConfig(mode="acceptEdits"),
            enable_skills=enabled,
            security_config=security.model_copy(update={"sandbox_mode": "off"}),
        )

    second = build(True)
    await collect(second.run("check"))
    result = client.requests[1].messages[-1].content
    assert "second workspace" in result[0].content and result[1].is_error
    assert not first._skill_tracker.recent_names()
    assert not (second_dir / "proof").exists()
    await collect(build(False).run("disabled"))
    assert "LoadSkill" not in names(client.requests[-1]) and registry.is_enabled("LoadSkill")


@pytest.mark.parametrize("limit", [50000, 100000])
async def test_long_inline_instructions_survive_output_budgets(
    tmp_path, security, skill_file, limit
):
    from treejcode.config import CompactionConfig

    body = "a" * 26000 + "important step" + "z" * 26000
    skill_file("long", body=body, options="allowedTools: []")
    agent, client, _ = make(
        tmp_path,
        security,
        [tools(("LoadSkill", {"name": "long"})), answer()],
        compaction_config=CompactionConfig(
            single_result_max_chars=limit, turn_results_max_chars=4000, spill_dir=tmp_path / "spill"
        ),
    )
    await collect(agent.run("expand"))
    assert body in client.requests[1].messages[-1].content[0].content


async def test_fork_compaction_uses_same_model(tmp_path, security, skill_file):
    skill_file("small", options="mode: fork\nmodel: small")
    agent, client, _ = make(
        tmp_path,
        security,
        [
            [ErrorEvent(message="too long", error_code="prompt_too_long")],
            answer("<summary>notes</summary>"),
            answer(),
        ],
    )
    events = await collect(agent.run_skill("small"))
    assert events[-1].final_text == "done"
    assert [r.model for r in client.requests] == ["small"] * 3


async def test_compact_reinjects_activated_inline(tmp_path, security, skill_file):
    from treejcode.config import CompactionConfig

    skill_file("large", body="x" * 3000)
    agent, _, _ = make(
        tmp_path,
        security,
        [answer(), answer("<summary>notes</summary>")],
        compaction_config=CompactionConfig(keep_recent_tokens=512),
    )
    await collect(agent.run_skill("large"))
    assert (await agent.compact()).status == "completed"
    opening = agent.conversation.messages[0].text_content()
    assert "<post-compact-context>" in opening and "Skill: large" in opening
    assert opening.count('<skill name="large"') == 1


async def test_pre_cancelled_skill_does_not_load_or_start(tmp_path, security):
    agent, client, _ = make(tmp_path, security, [])
    cancel = asyncio.Event()
    cancel.set()
    events = await collect(agent.run_skill("missing", cancel_event=cancel))
    assert events[-1].finish_reason == "cancelled" and agent.skill_manager.generation == 0
    assert not client.requests and not agent.is_running


async def test_cancel_while_fork_initializes_tools(tmp_path, security, monkeypatch):
    agent, client, _ = make(tmp_path, security, [])
    cancel = asyncio.Event()

    async def setup():
        cancel.set()
        await asyncio.Future()

    monkeypatch.setattr(agent, "init_mcp", setup)
    async with asyncio.timeout(2):
        events = await collect(agent.run_skill("review", cancel_event=cancel))
    assert events[-1].finish_reason == "cancelled"
    assert not client.requests and not agent.is_running


async def test_implicit_fork_does_not_time_out_while_waiting_for_approval(
    tmp_path, security, skill_file
):
    skill_file("ask", options="mode: fork")
    agent, client, _ = make(
        tmp_path,
        security,
        [tools(("LoadSkill", {"name": "ask"})), tools(WRITE), answer("denied"), answer()],
        interactive_permissions=True,
        config=AgentConfig(tool_timeout_seconds=0.1),
    )
    async for event in agent.run("invoke"):
        if event.type == "permission_request":
            # A human decision takes longer than the configured tool execution budget.
            await asyncio.sleep(0.2)
            assert agent.respond_permission(event.request_id, "deny")
    assert event.finish_reason == "completed" and len(client.requests) == 4
    assert client.requests[-1].messages[-1].content[0].content == "denied"


async def test_other_agent_cannot_enable_skills_in_disabled_loop(tmp_path, security):
    agent, client, registry = make(
        tmp_path,
        security,
        [tools(("LoadSkill", {"name": "commit"})), answer()],
        enable_skills=False,
    )
    other = AgentLoop(
        FakeLLMClient(),
        ConversationManager(),
        registry,
        ToolContext(tmp_path),
        security_config=security,
    )
    await collect(agent.run("no skills"))
    assert "LoadSkill" not in names(client.requests[0])
    assert client.requests[1].messages[-1].content[0].is_error
    assert not other._skill_tracker.recent_names()


async def test_fork_inherits_plan_mode_and_preserves_middleware(tmp_path, security, skill_file):
    from treejcode.tools import BaseTool, ToolResult

    skill_file("planned", options="mode: fork\nallowedTools: ['mcp__notes__*', WriteFile]")
    agent, client, registry = make(
        tmp_path,
        security,
        [tools(WRITE, ("mcp__notes__read", {})), answer()],
        config=AgentConfig(mode="plan"),
    )
    calls = []

    async def execute(params, ctx):
        return ToolResult(content="notes")

    async def middleware(tool, params, ctx, call_next):
        calls.append(tool.name)
        return await call_next(tool, params, ctx)

    registry.add_middleware(middleware)
    for name in ("mcp__notes__read", "mcp__notes__disabled", "mcp__other__read"):
        registry.register(
            BaseTool(name, "", {}, "read", execute), enabled=not name.endswith("disabled")
        )
    await collect(agent.run_skill("planned"))
    assert names(client.requests[0]) == {"mcp__notes__read", "WriteFile"}
    assert calls == ["mcp__notes__read"]
    assert "plan mode" in client.requests[1].messages[-1].content[0].content
