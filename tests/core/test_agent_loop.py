import asyncio
from contextlib import aclosing
from contextvars import ContextVar

import pytest

from treejcode.config import AgentConfig
from treejcode.llm.base import (
    ErrorEvent,
    MessageDoneEvent,
    TextDeltaEvent,
    ThinkingDeltaEvent,
    ThinkingSignatureEvent,
    ToolUseEvent,
    UsageEvent,
)
from treejcode.llm.fake import FakeLLMClient
from treejcode.security.models import SecurityConfig
from treejcode.session.manager import ConversationManager
from treejcode.session.models import Message, TokenUsage, ToolResultBlock
from treejcode.tools import BaseTool, ToolContext, ToolRegistry, ToolResult, setup_default_tools

_DONE = MessageDoneEvent()
_FOLLOWUP = [TextDeltaEvent(delta="Follow-up answer"), _DONE]


def _make_agent(tmp_path, responses, *, registry=None, config=None, **options):
    from treejcode.core import AgentLoop

    client = FakeLLMClient(responses)
    options.setdefault(
        "security_config", SecurityConfig(sandbox_mode="off", global_config_dir=tmp_path / "global")
    )
    agent = AgentLoop(
        client,
        ConversationManager(),
        registry or ToolRegistry(),
        ToolContext(cwd=tmp_path),
        config=config,
        os_name="OfflineOS",
        **options,
    )
    return agent, client


def _tool_turn(*calls):
    return [*calls, MessageDoneEvent(stop_reason="tool_use")]


def _call(call_id, name="Probe", index=0, **params):
    return ToolUseEvent(id=call_id, name=name, input=params, block_index=index)


def _register(registry, execute, *, name="Probe", category="read", concurrent=None):
    registry.register(BaseTool(name, "", {}, category, execute, is_concurrency_safe=concurrent))


async def _run(agent, user_message="Question", **kwargs):
    return [event async for event in agent.run(user_message, **kwargs)]


def _result_blocks(message):
    return [block for block in message.content if isinstance(block, ToolResultBlock)]


async def _assert_resumable(agent):
    before = agent.conversation.messages
    for index, message in enumerate(before):
        calls = message.tool_uses()
        if calls:
            assert [result.tool_use_id for result in _result_blocks(before[index + 1])] == [
                call.id for call in calls
            ]
        if results := _result_blocks(message):
            assert [result.tool_use_id for result in results] == [
                call.id for call in before[index - 1].tool_uses()
            ]
    assert not agent.is_running
    final = (await _run(agent, "follow up"))[-1]
    assert final.finish_reason == "completed"
    assert final.final_text == "Follow-up answer"
    assert agent.conversation.messages[:-2] == before


async def test_streams_thinking_text_and_usage_before_committing_turn(tmp_path):
    async def reply():
        yield ThinkingDeltaEvent(delta="Considering")
        yield ThinkingSignatureEvent(signature="signed")
        yield TextDeltaEvent(delta="Answer", block_index=1)
        yield UsageEvent(usage=TokenUsage(input_tokens=5, output_tokens=3))
        yield _DONE

    agent, client = _make_agent(
        tmp_path,
        [reply(), [UsageEvent(usage=TokenUsage(input_tokens=2, output_tokens=1)), *_FOLLOWUP]],
    )
    async with aclosing(agent.run("Question")) as stream:
        thinking = await anext(stream)
        assert (thinking.type, thinking.delta, thinking.iteration) == (
            "thinking_delta",
            "Considering",
            1,
        )
        text = await anext(stream)
        assert (text.type, text.delta, text.iteration) == ("text_delta", "Answer", 1)
        usage = await anext(stream)
        assert usage.total_usage.total_tokens == 8
        assert usage.turn_usage.total_tokens == 8
        assert agent.conversation.messages == (Message.user_text("Question"),)
        remaining = [event async for event in stream]

    turn, final = remaining
    assert (turn.type, turn.has_tool_use, turn.text) == ("turn_complete", False, "Answer")
    assert (final.finish_reason, final.iterations, final.final_text) == ("completed", 1, "Answer")
    assert final.total_usage.total_tokens == 8
    assert agent.conversation.messages[1].content[0].signature == "signed"
    assert [s["name"] for s in client.requests[0].tools] == [
        "LoadSkill",
        "Agent",
        "TaskOutput",
        "TeamCreate",
    ]
    assert str(tmp_path) in client.requests[0].system_prompt
    assert "OfflineOS" in client.requests[0].system_prompt
    next_events = await _run(agent, "Follow up")
    assert (next_events[0].turn_usage.total_tokens, next_events[0].total_usage.total_tokens) == (
        3,
        11,
    )
    await agent.aclose()
    assert client.closed


async def test_four_turn_react_flow_updates_history_and_enabled_schemas(tmp_path):
    (tmp_path / "a.txt").write_text("old")
    (tmp_path / "b.txt").write_text("second")
    registry = setup_default_tools(ToolRegistry(), allow_bash=False)
    agent, client = _make_agent(
        tmp_path,
        [
            _tool_turn(_call("glob", "Glob", pattern="*.txt")),
            _tool_turn(
                _call("a", "ReadFile", path="a.txt"), _call("b", "ReadFile", 1, path="b.txt")
            ),
            _tool_turn(_call("edit", "EditFile", path="a.txt", old_string="old", new_string="new")),
            [TextDeltaEvent(delta="Edited"), _DONE],
        ],
        registry=registry,
        config=AgentConfig(mode="acceptEdits"),
    )

    events = await _run(agent)

    assert events[-1].finish_reason == "completed"
    assert events[-1].iterations == 4
    assert events[-1].final_text == "Edited"
    assert [len(request.messages) for request in client.requests] == [1, 3, 5, 7]
    assert all(
        [schema["name"] for schema in request.tools]
        == [
            "ReadFile",
            "WriteFile",
            "EditFile",
            "Glob",
            "Grep",
            "LoadSkill",
            "Agent",
            "TaskOutput",
            "TeamCreate",
        ]
        for request in client.requests
    )
    assert [block.tool_use_id for block in _result_blocks(client.requests[2].messages[-1])] == [
        "a",
        "b",
    ]
    assert "second" in _result_blocks(client.requests[2].messages[-1])[1].content
    assert (tmp_path / "a.txt").read_text() == "new"


async def test_fast_tool_result_streams_first_but_history_uses_model_order(tmp_path):
    release = asyncio.Event()

    async def execute(params, ctx):
        if params["value"] == "slow":
            await release.wait()
        return ToolResult(content=params["value"])

    registry = ToolRegistry()
    _register(registry, execute)
    agent, client = _make_agent(
        tmp_path,
        [
            _tool_turn(_call("a", value="slow"), _call("b", index=1, value="fast")),
            _FOLLOWUP,
        ],
        registry=registry,
    )

    async with aclosing(agent.run("Question")) as stream:
        async for event in stream:
            if event.type == "tool_result":
                assert event.tool_use_id == "b"
                release.set()
                break
        assert (await asyncio.wait_for(anext(stream), 2)).tool_use_id == "a"
        assert [event async for event in stream][-1].finish_reason == "completed"

    assert [block.tool_use_id for block in _result_blocks(client.requests[1].messages[-1])] == [
        "a",
        "b",
    ]


@pytest.mark.parametrize("reason", ["max_tokens", "length"])
async def test_token_limit_finishes_with_partial_response(tmp_path, reason):
    agent, _ = _make_agent(
        tmp_path,
        [[TextDeltaEvent(delta="partial"), MessageDoneEvent(stop_reason=reason)], _FOLLOWUP],
    )
    final = (await _run(agent))[-1]
    assert (final.finish_reason, final.final_text) == ("max_tokens", "partial")
    assert agent.conversation.messages[-1] == Message.assistant_text("partial")
    await _assert_resumable(agent)


@pytest.mark.parametrize("partial", [False, True])
async def test_iteration_limit_does_not_execute_last_tool_call(tmp_path, partial):
    ran = []

    async def execute(params, ctx):
        ran.append(params["turn"])
        return ToolResult(content="ok")

    registry = ToolRegistry()
    _register(registry, execute)
    limiting_turn = _tool_turn(_call("limit", turn=2))
    if partial:
        limiting_turn.insert(0, TextDeltaEvent(delta="Partial", block_index=1))
    limiting_turn.insert(-1, UsageEvent(usage=TokenUsage(input_tokens=3, output_tokens=1)))
    agent, _ = _make_agent(
        tmp_path,
        [
            _tool_turn(_call("first", turn=1)),
            limiting_turn,
            _FOLLOWUP,
        ],
        registry=registry,
        config=AgentConfig(max_iterations=2),
    )

    events = await _run(agent)

    assert ran == [1]
    assert events[-2].has_tool_use is True
    assert (events[-1].finish_reason, events[-1].iterations) == ("max_iterations", 2)
    assert events[-1].final_text == ("Partial" if partial else "[Max iterations reached]")
    assert events[-1].total_usage.total_tokens == 4
    assert not agent.conversation.messages[-1].tool_uses()
    await _assert_resumable(agent)


async def test_pre_cancel_leaves_conversation_and_client_untouched(tmp_path):
    agent, client = _make_agent(tmp_path, [_FOLLOWUP])
    cancel = asyncio.Event()
    cancel.set()

    (final,) = await _run(agent, cancel_event=cancel)

    assert (final.finish_reason, final.iterations, final.final_text) == ("cancelled", 0, "")
    assert agent.conversation.messages == ()
    assert client.requests == []
    await _assert_resumable(agent)


@pytest.mark.parametrize("turn", [1, 2])
@pytest.mark.parametrize("stop", ["cancel_event", "task_cancel", "generator_close"])
async def test_stream_interrupt_closes_stream_and_keeps_valid_history(tmp_path, turn, stop):
    waiting = asyncio.Event()
    closed = asyncio.Event()
    cancel = asyncio.Event()

    async def interrupted():
        try:
            yield _call("uncommitted")
            yield UsageEvent(usage=TokenUsage(input_tokens=4))
            waiting.set()
            await asyncio.Future()
        finally:
            closed.set()

    responses = [interrupted(), _FOLLOWUP]
    if turn == 2:
        responses.insert(0, _tool_turn(_call("first")))
    agent, _ = _make_agent(tmp_path, responses)
    if stop == "generator_close":
        async with aclosing(agent.run("Question", cancel_event=cancel)) as stream:
            async for event in stream:
                if event.type == "usage":
                    break
    else:
        task = asyncio.create_task(_run(agent, cancel_event=cancel))
        await asyncio.wait_for(waiting.wait(), 2)
        if stop == "task_cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            cancel.set()
            final = (await asyncio.wait_for(task, 2))[-1]
            assert (final.finish_reason, final.iterations) == ("cancelled", turn)
    assert closed.is_set()
    if turn == 2:
        messages = agent.conversation.messages
        assert len(messages) == 4
        assert _result_blocks(messages[2])[0].tool_use_id == "first"
        assert messages[-1] == Message.assistant_text("[Cancelled]")
        assert agent.conversation.total_usage.input_tokens == 4
    else:
        assert agent.conversation.messages == ()
    await _assert_resumable(agent)


@pytest.mark.parametrize("turn", [1, 2])
@pytest.mark.parametrize("failure", ["event", "eof", "exception"])
async def test_llm_failure_self_heals_and_reports_error(tmp_path, turn, failure):
    closed = asyncio.Event()

    async def failed():
        try:
            yield _call("uncommitted")
            if failure == "event":
                yield ErrorEvent(message="Unavailable", status_code=503)
            if failure == "exception":
                raise RuntimeError("Connection gone")
        finally:
            closed.set()

    responses = [failed(), _FOLLOWUP]
    if turn == 2:
        responses.insert(0, _tool_turn(_call("first")))
    agent, _ = _make_agent(tmp_path, responses)

    events = await _run(agent)

    error, final = events[-2:]
    assert error.type == "error"
    assert error.message
    assert error.status_code == (503 if failure == "event" else None)
    assert (final.finish_reason, final.iterations) == ("error", turn)
    assert closed.is_set()
    if turn == 2:
        assert _result_blocks(agent.conversation.messages[2])[0].tool_use_id == "first"
        assert agent.conversation.messages[-1] == Message.assistant_text("[Error]")
    else:
        assert agent.conversation.messages == ()
    await _assert_resumable(agent)


@pytest.mark.parametrize("stop", ["cancel_event", "task_cancel"])
async def test_tool_interrupt_preserves_finished_results_and_fills_unfinished(tmp_path, stop):
    started = asyncio.Event()
    stopped = asyncio.Event()
    cancel = asyncio.Event()
    ran = []

    async def execute(params, ctx):
        ran.append(params["value"])
        if params["value"] == "finished":
            return ToolResult(content="success")
        try:
            started.set()
            await asyncio.Future()
        finally:
            stopped.set()

    registry = ToolRegistry()
    _register(registry, execute, category="command")
    agent, _ = _make_agent(
        tmp_path,
        [
            _tool_turn(
                _call("a", value="finished"),
                _call("b", index=1, value="running"),
                _call("c", index=2, value="unstarted"),
            ),
            _FOLLOWUP,
        ],
        registry=registry,
        config=AgentConfig(mode="bypassPermissions"),
    )

    task = asyncio.create_task(_run(agent, cancel_event=cancel))
    await asyncio.wait_for(started.wait(), 2)
    if stop == "task_cancel":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        cancel.set()
        events = await asyncio.wait_for(task, 2)
        assert events[-1].finish_reason == "cancelled"
    assert stopped.is_set()
    assert ran == ["finished", "running"]
    assert [
        (block.tool_use_id, block.content, block.is_error)
        for block in _result_blocks(agent.conversation.messages[2])
    ] == [
        ("a", "success", False),
        ("b", "Tool execution cancelled by user.", True),
        ("c", "Tool execution cancelled by user.", True),
    ]
    assert agent.conversation.messages[-1] == Message.assistant_text("[Cancelled]")
    await _assert_resumable(agent)


async def test_close_while_result_pending_keeps_completed_peer_and_cancels_slow_tool(tmp_path):
    slow_started = asyncio.Event()
    slow_closed = asyncio.Event()
    peer_completed = asyncio.Event()
    release_peer = asyncio.Event()

    async def execute(params, ctx):
        if params["value"] == "slow":
            try:
                slow_started.set()
                await asyncio.Future()
            finally:
                slow_closed.set()
        await slow_started.wait()
        if params["value"] == "peer":
            await release_peer.wait()
            peer_completed.set()
        return ToolResult(content=params["value"])

    registry = ToolRegistry()
    _register(registry, execute)
    agent, _ = _make_agent(
        tmp_path,
        [
            _tool_turn(
                _call("slow", value="slow"),
                _call("fast", index=1, value="fast"),
                _call("peer", index=2, value="peer"),
            ),
            _FOLLOWUP,
        ],
        registry=registry,
    )
    async with aclosing(agent.run("Question")) as stream:
        async for event in stream:
            if event.type == "tool_result":
                assert event.tool_use_id == "fast"
                release_peer.set()
                await asyncio.wait_for(peer_completed.wait(), 2)
                break
    assert slow_closed.is_set()
    assert [
        (block.tool_use_id, block.is_error)
        for block in _result_blocks(agent.conversation.messages[2])
    ] == [("slow", True), ("fast", False), ("peer", False)]
    await _assert_resumable(agent)


async def test_duplicate_tool_ids_are_rejected_before_committing(tmp_path):
    agent, _ = _make_agent(
        tmp_path,
        [
            _tool_turn(_call("duplicate"), _call("duplicate", index=1)),
            _FOLLOWUP,
        ],
    )

    events = await _run(agent)

    assert events[-1].finish_reason == "error"
    assert "duplicate" in events[-2].message.lower()
    assert agent.conversation.messages == ()
    await _assert_resumable(agent)


async def test_plan_mode_is_local_and_run_rejects_reentrancy_or_mode_change(tmp_path):
    registry = setup_default_tools(ToolRegistry())
    registry.disable("ReadFile")
    config = AgentConfig(mode="plan", plan_file="design.md")
    agent, client = _make_agent(
        tmp_path,
        [
            _tool_turn(
                _call("write", "WriteFile", path="other.md", content="blocked"),
                _call("plan", "WriteFile", 1, path="design.md", content="allowed"),
                _call("disabled", "ReadFile", 2, path="design.md"),
                _call("unknown", "Missing", 3),
            ),
            _FOLLOWUP,
        ],
        registry=registry,
        config=config,
    )
    config.plan_file = "other.md"
    agent.config.plan_file = "other.md"

    async with aclosing(agent.run("Question")) as stream:
        assert (await anext(stream)).type == "turn_complete"
        with pytest.raises(RuntimeError, match="already running"):
            await _run(agent)
        with pytest.raises(RuntimeError):
            agent.set_mode("default")
        with pytest.raises(RuntimeError):
            agent.toggle_mode()
        assert [event async for event in stream][-1].finish_reason == "completed"

    first, followup = client.requests
    assert first.system_prompt == followup.system_prompt
    assert "Plan Mode is active" not in first.system_prompt
    assert "<system-reminder>\nPlan Mode is active" in first.messages[-1].content[-1].text
    assert "<system-reminder>\nPlan Mode is active" in followup.messages[-1].content[-1].text
    assert (tmp_path / "design.md").read_text() == "allowed"
    assert not (tmp_path / "other.md").exists()
    results = _result_blocks(client.requests[1].messages[-1])
    assert [result.is_error for result in results] == [True, False, True, True]
    assert "disabled" in results[2].content
    assert "Unknown tool" in results[3].content
    assert registry._middleware == []
    result = await registry.execute(
        "WriteFile", {"path": "other.md", "content": "registry default"}, ToolContext(cwd=tmp_path)
    )
    assert not result.is_error
    assert agent.toggle_mode() == "default"


async def test_prompt_snapshots_environment_and_projects_mode_and_custom_reminders(
    tmp_path, monkeypatch
):
    from treejcode.core import AgentLoop, EnvironmentContext, PromptContext, ReminderItem
    from treejcode.core import agent_loop as loop_module

    collected = []
    contexts = []

    async def collect(cwd, *, os_name=None):
        collected.append((cwd, os_name))
        return EnvironmentContext(cwd, os_name, "2026-12-11", True, "feature")

    class CustomReminders:
        def get_reminders(self, context):
            contexts.append(context)
            return (
                ReminderItem("Stable context", "prefix"),
                ReminderItem(f"Current iteration {context.iteration}"),
            )

    async def probe(params, context):
        return ToolResult(content="Probe output")

    monkeypatch.setattr(loop_module, "collect_environment", collect)
    client = FakeLLMClient([[_DONE], _tool_turn(_call("probe")), _FOLLOWUP, [_DONE]])
    registry = ToolRegistry()
    _register(registry, probe)
    conversation = ConversationManager()
    agent = AgentLoop(
        client,
        conversation,
        registry,
        ToolContext(cwd=tmp_path),
        os_name="OfflineOS",
        reminder_providers=[CustomReminders()],
        security_config=SecurityConfig(sandbox_mode="off", global_config_dir=tmp_path / "global"),
    )
    assert collected == []
    assert (await _run(agent, "Default"))[-1].finish_reason == "completed"
    assert agent.toggle_mode() == "acceptEdits"
    assert agent.toggle_mode() == "plan"
    assert (await _run(agent, "Plan"))[-1].finish_reason == "completed"
    assert agent.toggle_mode() == "default"
    assert (await _run(agent, "Follow up"))[-1].finish_reason == "completed"

    assert collected == [(tmp_path, "OfflineOS")]
    assert contexts == [
        PromptContext(
            tmp_path,
            mode,
            "plan.md",
            iteration,
            ("Probe", "LoadSkill", "Agent", "TaskOutput", "TeamCreate"),
        )
        for mode, iteration in (("default", 1), ("plan", 1), ("plan", 2), ("default", 1))
    ]
    assert len({request.system_prompt for request in client.requests}) == 1
    assert "Git repository: yes (branch: feature)" in client.requests[0].system_prompt
    for request, context in zip(client.requests, contexts, strict=True):
        assert request.messages[0].content[0].text == (
            "<system-reminder>\nStable context\n</system-reminder>"
        )
        assert any(
            "Plan Mode is active" in message.text_content() for message in request.messages
        ) is (context.mode == "plan")
        assert f"Current iteration {context.iteration}" in request.messages[-1].content[-1].text
    assert client.requests[2].messages[-1].content[0].content == "Probe output"
    assert all(
        "<system-reminder>" not in message.text_content() for message in conversation.messages
    )


async def test_cancelling_environment_collection_leaves_it_retryable(tmp_path, monkeypatch):
    from treejcode.core import EnvironmentContext
    from treejcode.core import agent_loop as loop_module

    started = asyncio.Event()
    closed = asyncio.Event()

    async def collect(cwd, *, os_name=None):
        if not started.is_set():
            started.set()
            try:
                await asyncio.Future()
            finally:
                closed.set()
        return EnvironmentContext(cwd, os_name, "2026-12-11")

    monkeypatch.setattr(loop_module, "collect_environment", collect)
    agent, client = _make_agent(tmp_path, [_FOLLOWUP])
    cancelled = asyncio.Event()
    task = asyncio.create_task(_run(agent, cancel_event=cancelled))
    await asyncio.wait_for(started.wait(), timeout=2)
    cancelled.set()
    events = await asyncio.wait_for(task, timeout=2)
    assert events[-1].finish_reason == "cancelled"
    assert closed.is_set()
    assert agent.conversation.messages == ()
    assert client.requests == []
    await _assert_resumable(agent)


async def test_explicit_pipeline_and_environment_are_used_directly(tmp_path, monkeypatch):
    from treejcode.core import AgentLoop, EnvironmentContext, PromptPipeline
    from treejcode.core import agent_loop as loop_module

    async def unexpected_collection(*args, **kwargs):
        pytest.fail("An injected environment must not be collected again")

    monkeypatch.setattr(loop_module, "collect_environment", unexpected_collection)
    client = FakeLLMClient([[_DONE]])
    args = (client, ConversationManager(), ToolRegistry(), ToolContext(cwd=tmp_path))
    pipeline = PromptPipeline(base_system_prompt="Injected base")
    for conflicts in ({"base_system_prompt": ""}, {"reminder_providers": []}):
        with pytest.raises(ValueError, match="prompt_pipeline"):
            AgentLoop(*args, prompt_pipeline=pipeline, **conflicts)

    environment = EnvironmentContext(tmp_path, "SnapshotOS", "2026-12-11")
    agent = AgentLoop(
        *args,
        prompt_pipeline=pipeline,
        enable_subagents=False,
        enable_skills=False,
        environment=environment,
        config=AgentConfig(mode="plan"),
        security_config=SecurityConfig(sandbox_mode="off", global_config_dir=tmp_path / "global"),
    )
    assert (await _run(agent))[-1].finish_reason == "completed"
    (request,) = client.requests
    assert request.system_prompt == f"Injected base\n\n{environment.render()}"
    assert request.messages == (Message.user_text("Question"),)


@pytest.mark.parametrize("interrupt", [False, True])
async def test_llm_stream_reads_and_closes_in_one_context(tmp_path, interrupt):
    context = ContextVar("stream_context", default="")
    waiting = asyncio.Event()
    closed = asyncio.Event()
    cancel = asyncio.Event()

    async def reply():
        token = context.set("open")
        try:
            yield TextDeltaEvent(delta="Answer")
            waiting.set()
            assert context.get() == "open"
            if interrupt:
                await asyncio.Future()
            yield _DONE
        finally:
            context.reset(token)
            closed.set()

    agent, _ = _make_agent(tmp_path, [reply(), _FOLLOWUP])
    task = asyncio.create_task(_run(agent, cancel_event=cancel))
    if interrupt:
        await asyncio.wait_for(waiting.wait(), 2)
        cancel.set()
    events = await asyncio.wait_for(task, 2)
    assert events[-1].finish_reason == ("cancelled" if interrupt else "completed")
    assert closed.is_set()
    assert context.get() == ""
    await _assert_resumable(agent)


async def test_external_cancel_lets_already_cancelled_tool_finish_cleanup(tmp_path):
    started = asyncio.Event()
    cleaning = asyncio.Event()
    release = asyncio.Event()
    cleaned = asyncio.Event()
    cancel = asyncio.Event()

    async def execute(params, ctx):
        try:
            started.set()
            await asyncio.Future()
        finally:
            cleaning.set()
            await release.wait()
            cleaned.set()

    registry = ToolRegistry()
    _register(registry, execute, category="command")
    agent, _ = _make_agent(
        tmp_path,
        [_tool_turn(_call("tool")), _FOLLOWUP],
        registry=registry,
        config=AgentConfig(mode="bypassPermissions"),
    )
    task = asyncio.create_task(_run(agent, cancel_event=cancel))
    try:
        await asyncio.wait_for(started.wait(), 2)
        cancel.set()
        await asyncio.wait_for(cleaning.wait(), 2)
        task.cancel()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)

    assert task.cancelled()
    assert cleaned.is_set()
    await _assert_resumable(agent)


async def test_tool_start_event_does_not_share_nested_arguments_with_execution(tmp_path):
    async def execute(params, ctx):
        return ToolResult(content=params["nested"]["value"])

    registry = ToolRegistry()
    _register(registry, execute)
    agent, client = _make_agent(
        tmp_path,
        [_tool_turn(_call("tool", nested={"value": "model"})), _FOLLOWUP],
        registry=registry,
    )
    async with aclosing(agent.run("Question")) as stream:
        assert (await anext(stream)).type == "turn_complete"
        start = await anext(stream)
        assert start.type == "tool_use_start"
        start.input["nested"]["value"] = "changed by consumer"

        assert (await anext(stream)).content == "model"
        assert [event async for event in stream][-1].finish_reason == "completed"

    assert client.requests[1].messages[-2].tool_uses()[0].input == {"nested": {"value": "model"}}


async def test_blacklist_and_user_denial_return_results_and_model_continues(tmp_path):
    requests = []

    class Deny:
        async def request_approval(self, request):
            requests.append(request)
            return "deny"

    agent, client = _make_agent(
        tmp_path,
        [
            _tool_turn(
                _call("unsafe", "Bash", command="rm -rf /"),
                _call("write", "WriteFile", 1, path="draft", content="unapproved"),
            ),
            _FOLLOWUP,
        ],
        registry=setup_default_tools(ToolRegistry()),
        security_config=SecurityConfig(sandbox_mode="off", global_config_dir=tmp_path / "global"),
        approval_handler=Deny(),
        interactive_permissions=True,
    )
    events = await _run(agent)
    assert [request.tool_use_id for request in requests] == ["write"]
    assert not any(event.type == "permission_request" for event in events)
    unsafe, write = _result_blocks(client.requests[1].messages[-1])
    assert unsafe.is_error and "blacklist" in unsafe.content
    assert write.is_error and "denied by user" in write.content
    assert events[-1].finish_reason == "completed"
    assert not (tmp_path / "draft").exists()


async def test_cancel_pending_permission_records_result_and_ignores_late_response(tmp_path):
    cancel = asyncio.Event()
    agent, _ = _make_agent(
        tmp_path,
        [_tool_turn(_call("write", "WriteFile", path="draft", content="no")), _FOLLOWUP],
        registry=setup_default_tools(ToolRegistry()),
        interactive_permissions=True,
    )
    async with aclosing(agent.run("question", cancel_event=cancel)) as stream:
        async for event in stream:
            if event.type == "permission_request":
                assert event.model_dump()["tool_use_id"] == "write"
                assert event.iteration == 1
                cancel.set()
                break
        else:
            pytest.fail("No approval request received")
        assert (await anext(stream)).finish_reason == "cancelled"
    assert not agent.respond_permission(event.request_id, "allow_once")
    (result,) = _result_blocks(agent.conversation.messages[-2])
    assert result.is_error and result.content == "Tool execution cancelled by user."
    assert not (tmp_path / "draft").exists()
    await _assert_resumable(agent)


async def test_interactive_approval_wait_excluded_from_timeout_and_duration(tmp_path, monkeypatch):
    import time

    real_monotonic = time.monotonic
    clock_offset = 0.0

    def clock():
        return real_monotonic() + clock_offset

    monkeypatch.setattr("treejcode.core.scheduler.time", type("Clock", (), {"monotonic": clock}))
    registry = ToolRegistry()

    async def execute(params, ctx):
        return ToolResult(content="ran")

    _register(registry, execute, category="write")
    agent, _ = _make_agent(
        tmp_path,
        [_tool_turn(_call("write")), _FOLLOWUP],
        registry=registry,
        config=AgentConfig(tool_timeout_seconds=0.02),
        interactive_permissions=True,
    )
    async with aclosing(agent.run("question")) as stream:
        async for event in stream:
            if event.type == "permission_request":
                await asyncio.sleep(0.05)
                clock_offset = 60
                assert agent.respond_permission(event.request_id, "allow_once")
                assert not agent.respond_permission(event.request_id, "deny")
                break
        else:
            pytest.fail("No approval request received")
        result = await anext(stream)
        assert result.type == "tool_result"
        assert (result.content, result.is_error) == ("ran", False)
        assert result.duration_ms < 60_000
        assert [event async for event in stream][-1].finish_reason == "completed"


async def test_headless_ask_with_invalid_rule_store_fails_as_tool_error(tmp_path):
    root = tmp_path / ".treejcode"
    root.mkdir()
    (root / "permissions.json").write_text("[invalid")
    agent, _ = _make_agent(
        tmp_path,
        [_tool_turn(_call("read", "ReadFile", path="anything")), _FOLLOWUP],
        registry=setup_default_tools(ToolRegistry()),
        security_config=SecurityConfig(sandbox_mode="off", global_config_dir=tmp_path / "global"),
    )
    events = await _run(agent)
    (result,) = [event for event in events if event.type == "tool_result"]
    assert result.is_error and "Invalid permissions file" in result.content
    assert events[-1].finish_reason == "completed"


async def test_sandbox_startup_error_blocks_bash_and_mode_switch_can_recover(tmp_path):
    from treejcode.security.os_sandbox import OsSandbox

    async def fail(argv):
        return False

    security = SecurityConfig(
        sandbox_mode="enabled", sandbox_explicit=True, global_config_dir=tmp_path / "global"
    )
    agent, _ = _make_agent(
        tmp_path,
        [_tool_turn(_call("bash", "Bash", command="pwd")), _FOLLOWUP],
        registry=setup_default_tools(ToolRegistry()),
        config=AgentConfig(mode="bypassPermissions"),
        security_config=security,
        sandbox=OsSandbox(security, probe_runner=fail),
    )
    events = await _run(agent)
    (result,) = [event for event in events if event.type == "tool_result"]
    assert result.is_error and "/sandbox off" in result.content
    assert events[-1].finish_reason == "completed"
    assert (await agent.set_sandbox_mode("off")).effective_mode == "off"
    assert [agent.toggle_mode() for _ in range(4)] == ["default", "acceptEdits", "plan", "default"]


async def test_probed_auto_mode_wraps_bash_even_with_plain_default_registry(tmp_path, monkeypatch):
    from treejcode.core import EnvironmentContext
    from treejcode.security.os_sandbox import OsSandbox

    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/bwrap" if name == "bwrap" else None)

    async def probe(argv):
        return True

    async def wrap(*argv, **params):
        assert argv[0] == "/usr/bin/bwrap"
        assert argv[-3:] == ("/bin/sh", "-c", "pwd")
        stdout = asyncio.StreamReader()
        stdout.feed_data(b"sandboxed")
        stdout.feed_eof()
        stderr = asyncio.StreamReader()
        stderr.feed_eof()

        class Process:
            async def wait(self):
                return 0

        process = Process()
        process.stdout, process.stderr = stdout, stderr
        return process

    monkeypatch.setattr("asyncio.create_subprocess_exec", wrap)
    security = SecurityConfig(global_config_dir=tmp_path / "global", sandbox_seccomp=False)
    agent, _ = _make_agent(
        tmp_path,
        [_tool_turn(_call("bash", "Bash", command="pwd")), _FOLLOWUP],
        registry=setup_default_tools(ToolRegistry()),
        security_config=security,
        sandbox=OsSandbox(security, probe_runner=probe),
        environment=EnvironmentContext(tmp_path, "OfflineOS", "2026-12-11"),
    )
    events = await _run(agent)
    (result,) = [event for event in events if event.type == "tool_result"]
    assert not result.is_error and result.content == "sandboxed"
    assert agent.sandbox_status.effective_mode == "auto_allow"


async def test_mcp_deferred_tool_is_visible_next_turn_and_uses_permission_pipeline(
    tmp_path,
    local_mcp_server,
):
    from treejcode.config import MCPSettings
    from treejcode.mcp.manager import MCPManager

    name = "mcp__notes__lookup"
    security = SecurityConfig(sandbox_mode="off", global_config_dir=tmp_path / "global")
    local_mcp_server.with_name("permissions.json").write_text(
        '{"rules":[{"rule":"mcp__notes__*","effect":"allow"},'
        '{"rule":"mcp__notes__lookup(*blocked*)","effect":"deny"}]}',
        encoding="utf-8",
    )
    manager = MCPManager(tmp_path, security, MCPSettings(context_window_tokens=1000))
    try:
        agent, client = _make_agent(
            tmp_path,
            [
                _tool_turn(_call("search", "ToolSearch", query=f"select:{name}")),
                _tool_turn(
                    _call("invalid", name),
                    _call("deny", name, index=1, query="blocked"),
                    _call("allow", name, index=2, query="hello"),
                ),
                _FOLLOWUP,
            ],
            registry=setup_default_tools(ToolRegistry()),
            security_config=security,
            mcp_manager=manager,
        )
        events = await _run(agent)
        assert events[-1].finish_reason == "completed"
        first, second, _ = client.requests
        assert {schema["name"] for schema in first.tools} >= {"ToolSearch", "ReadFile"}
        assert name not in {schema["name"] for schema in first.tools}
        assert "<system-reminder>" in first.messages[0].text_content()
        assert name in first.messages[0].text_content()
        assert name in {schema["name"] for schema in second.tools}
        assert name not in second.messages[0].text_content()

        results = {event.tool_use_id: event for event in events if event.type == "tool_result"}
        assert results["invalid"].is_error and "missing required" in results["invalid"].content
        assert results["deny"].is_error and "Matched deny rule" in results["deny"].content
        assert not results["allow"].is_error and results["allow"].content == "fixture reply: hello"
        await agent.aclose()
        assert client.closed
        assert all(status.state == "closed" for status in await agent.init_mcp())
    finally:
        await manager.aclose()


async def test_auto_compact_between_tool_turns(tmp_path):
    from treejcode.config import CompactionConfig

    first = UsageEvent(usage=TokenUsage(input_tokens=168000, cache_read_input_tokens=4))
    second = UsageEvent(usage=TokenUsage(input_tokens=42, cache_creation_input_tokens=2))
    agent, client = _make_agent(
        tmp_path,
        [[first, *_tool_turn(_call("a"))], [second, *_FOLLOWUP], _FOLLOWUP],
        compaction_config=CompactionConfig(keep_recent_tokens=512),
    )
    events = await _run(agent, "q" * 3000)
    assert [e.type for e in events if e.type.startswith("compaction")] == [
        "compaction_start",
        "compaction_complete",
    ]
    assert events[-1].finish_reason == "completed" and events[-1].iterations == 2
    assert events[-1].total_usage == TokenUsage(
        input_tokens=168042, cache_read_input_tokens=4, cache_creation_input_tokens=2
    )
    assert events[0].total_usage.cache_read_input_tokens == 4
    assert client.requests[1].max_tokens == 20000 and agent.estimated_context_tokens < 10000
    assert client.requests[2].messages[-2].tool_uses()[0].id == "a"


@pytest.mark.parametrize("fails", [False, True])
async def test_emergency_once(tmp_path, fails):
    error = ErrorEvent(message="overflow", error_code="prompt_too_long")
    agent, client = _make_agent(
        tmp_path,
        [[TextDeltaEvent(delta="discard"), error], _FOLLOWUP, [error] if fails else _FOLLOWUP],
    )
    events = await _run(agent)
    assert len(client.requests) == 3 and client.requests[1].tools is None
    assert [e.trigger for e in events if e.type == "compaction_start"] == ["emergency"]
    assert events[-1].finish_reason == ("error" if fails else "completed")
    if fails:
        assert events[-2].type == "error"
    else:
        assert agent.conversation.messages[-1].text_content() == "Follow-up answer"


async def test_manual_and_spill(tmp_path):
    from treejcode.config import CompactionConfig

    registry = ToolRegistry()

    async def tool(params, ctx):
        return ToolResult(content="log" * 20000)

    _register(registry, tool)
    agent, client = _make_agent(
        tmp_path,
        [_tool_turn(_call("log")), _FOLLOWUP, _FOLLOWUP],
        registry=registry,
        session_id="s",
        compaction_config=CompactionConfig(keep_recent_tokens=512, spill_dir=tmp_path),
    )
    async with aclosing(agent.run("hi")) as stream:
        await anext(stream)
        with pytest.raises(RuntimeError):
            await agent.compact()
        events = [e async for e in stream]
    assert next(e for e in events if e.type == "tool_result").content.startswith(
        "<persisted-output>"
    )
    assert (tmp_path / "s/log.txt").read_text() == "log" * 20000
    assert (await agent.compact(instructions="focus")).status == "completed"
    assert "focus" in client.requests[-1].messages[-1].text_content()
    assert agent.conversation.messages[-1].role == "assistant"


async def test_auto_skip_is_not_a_failure(tmp_path):
    agent, client = _make_agent(
        tmp_path, [[UsageEvent(usage=TokenUsage(input_tokens=168000)), *_FOLLOWUP], _FOLLOWUP]
    )
    await _run(agent)
    events = await _run(agent)
    assert events[-1].finish_reason == "completed"
    assert not any(e.type.startswith("compaction") for e in events)
    assert len(client.requests) == 2


async def test_read_file_reinjected_after_compaction(tmp_path):
    from treejcode.config import CompactionConfig

    (tmp_path / "notes").write_text("x" * 3000)
    agent, client = _make_agent(
        tmp_path,
        [_tool_turn(_call("read", "ReadFile", path="notes")), _FOLLOWUP, _FOLLOWUP],
        registry=setup_default_tools(ToolRegistry()),
        compaction_config=CompactionConfig(keep_recent_tokens=512),
    )
    await _run(agent)
    result = await agent.compact()
    assert result.reinjected_files == (str(tmp_path / "notes"),)
    opening = agent.conversation.messages[0]
    assert len(opening.content) == 2 and "<post-compact-context>" in opening.content[1].text


async def test_reinjection_uses_approved_target(tmp_path):
    from treejcode.config import CompactionConfig

    allowed = tmp_path / "allowed"
    allowed.write_text("allowed content")
    other = tmp_path / "other"
    other.write_text("other content")
    link = tmp_path / "link"
    link.symlink_to(allowed)
    registry = ToolRegistry()

    async def read(params, ctx):
        link.unlink()
        link.symlink_to(other)
        return ToolResult(content="x" * 3000)

    _register(registry, read, name="ReadFile")
    agent, client = _make_agent(
        tmp_path,
        [_tool_turn(_call("read", "ReadFile", path="link")), _FOLLOWUP, _FOLLOWUP],
        registry=registry,
        compaction_config=CompactionConfig(keep_recent_tokens=512),
    )
    await _run(agent)
    result = await agent.compact()
    assert result.reinjected_files == (str(allowed),)
    assert "other content" not in agent.conversation.messages[0].text_content()


async def test_wal(tmp_path, monkeypatch):
    import json

    from treejcode.config import SessionConfig
    from treejcode.session import SessionManager

    manager = SessionManager(tmp_path, SecurityConfig(), SessionConfig())
    active = await manager.create_session()
    agent, _ = _make_agent(
        tmp_path,
        [
            _tool_turn(_call("t")),
            _FOLLOWUP,
            [ErrorEvent(message="oops")],
            [TextDeltaEvent(delta="partial"), ErrorEvent(message="oops")],
            _FOLLOWUP,
        ],
        active_session=active,
    )
    before = []
    original = active.writer.append

    async def observe(record):
        await original(record)
        before.append((record.type, len(agent.conversation.messages)))

    monkeypatch.setattr(active.writer, "append", observe)
    assert (await _run(agent))[-1].finish_reason == "completed"
    assert (await _run(agent))[-1].finish_reason == "error"
    await _run(agent)
    assert before == [("message", i) for i in range(5)] + [
        ("rollback", 5),
        ("message", 4),
        ("message", 5),
    ]
    assert (await manager.resume_session())[1].messages == agent.conversation.messages
    assert (
        json.loads(active.path.read_text().splitlines()[-1])["message"]["content"][0]["text"]
        == "partial"
    )

    async def fail(record):
        raise OSError("disk full")

    monkeypatch.setattr(active.writer, "append", fail)
    events = await _run(agent)
    assert events[-1].finish_reason == "completed"
    assert len([e for e in events if e.type == "session_notice" and e.level == "warning"]) == 2
    assert len(agent.conversation.messages) == 8


async def test_resume(tmp_path, monkeypatch):
    from treejcode.config import MemoryConfig, SessionConfig
    from treejcode.memory import MemoryCoordinator, MemoryStore
    from treejcode.session import SessionManager

    security = SecurityConfig(global_config_dir=tmp_path / "global", sandbox_mode="off")
    now = 1
    manager = SessionManager(tmp_path, security, SessionConfig(), clock=lambda: now)
    active = await manager.create_session()
    for _ in range(12):
        await active.append_message(Message.user_text("x" * 1400))
        await active.append_message(Message.assistant_text("answer"))
    now += 32 * 86_400_000
    active, recovered = await manager.resume_session()
    path = tmp_path / "TREEJCODE.md"
    path.write_text("initial snapshot")

    async def summary():
        path.write_text("refreshed snapshot")
        yield TextDeltaEvent(delta="<summary>handoff</summary>")
        yield _DONE

    client = FakeLLMClient([summary(), _FOLLOWUP])
    from treejcode.core import AgentLoop

    coordinator = MemoryCoordinator(
        client, MemoryStore(tmp_path, security, MemoryConfig(auto_memory_enabled=False)), manager
    )
    agent = AgentLoop(
        client,
        ConversationManager(),
        ToolRegistry(),
        ToolContext(tmp_path),
        security_config=security,
        active_session=active,
        session_manager=manager,
        recovered_session=recovered,
        memory_coordinator=coordinator,
        context_window_tokens=6000,
    )
    before = []
    original = active.append_compaction

    async def observe(*args, **kwargs):
        before.append(len(agent.conversation.messages))
        await original(*args, **kwargs)

    monkeypatch.setattr(active, "append_compaction", observe)
    startup = await agent.initialize_session()
    assert before == [24] and len(agent.conversation.messages) < 24
    assert any(e.type == "compaction_complete" for e in startup)
    assert any(e.type == "session_notice" and "hours" in e.message for e in startup)
    assert not await agent.initialize_session()
    assert (await manager.resume_session())[1].messages == agent.conversation.messages
    await _run(agent)
    prefix = client.requests[-1].messages[0].text_content()
    assert "refreshed snapshot" in prefix and "ReadFile" in prefix and "hours ago" in prefix
    assert "refreshed snapshot" not in active.path.read_text()
    await agent.aclose()


async def test_background(tmp_path):
    from treejcode.config import MemoryConfig
    from treejcode.core import AgentLoop
    from treejcode.memory import MemoryCoordinator, MemoryStore

    started = asyncio.Event()
    stopped = asyncio.Event()

    async def pending():
        try:
            started.set()
            await asyncio.Event().wait()
            yield _DONE
        finally:
            assert not client.closed
            stopped.set()

    client = FakeLLMClient(
        [
            [ErrorEvent(message="failed")],
            [MessageDoneEvent(stop_reason="length")],
            _FOLLOWUP,
            pending(),
        ]
    )
    security = SecurityConfig(global_config_dir=tmp_path / "global", sandbox_mode="off")
    memory = MemoryCoordinator(client, MemoryStore(tmp_path, security, MemoryConfig()), None)
    agent = AgentLoop(
        client,
        ConversationManager(),
        ToolRegistry(),
        ToolContext(tmp_path),
        security_config=security,
        memory_coordinator=memory,
    )
    cancel = asyncio.Event()
    cancel.set()
    assert (await _run(agent, cancel_event=cancel))[-1].finish_reason == "cancelled"
    assert (await _run(agent))[-1].finish_reason == "error"
    assert (await _run(agent))[-1].finish_reason == "max_tokens"
    assert (await _run(agent))[-1].finish_reason == "completed"
    await asyncio.wait_for(started.wait(), 2)
    await agent.aclose()
    assert stopped.is_set() and client.closed and len(client.requests) == 4


async def test_early_close_after_completion_still_extracts(tmp_path):
    from treejcode.config import MemoryConfig
    from treejcode.core import AgentLoop
    from treejcode.memory import MemoryCoordinator, MemoryStore

    started = asyncio.Event()

    async def extract():
        started.set()
        yield TextDeltaEvent(delta='{"actions":[]}')
        yield _DONE

    client = FakeLLMClient([_FOLLOWUP, extract()])
    security = SecurityConfig(global_config_dir=tmp_path / "global", sandbox_mode="off")
    agent = AgentLoop(
        client,
        ConversationManager(),
        ToolRegistry(),
        ToolContext(tmp_path),
        security_config=security,
        memory_coordinator=MemoryCoordinator(
            client, MemoryStore(tmp_path, security, MemoryConfig())
        ),
    )
    try:
        async with aclosing(agent.run("request")) as stream:
            async for event in stream:
                if event.type == "loop_complete":
                    break
        await asyncio.wait_for(started.wait(), 1)
    finally:
        await agent.aclose()


async def test_runtime_session_switch_resets_trackers_and_restores_usage(tmp_path):
    from treejcode.config import MemoryConfig, SessionConfig
    from treejcode.core import PostCompactContext, PromptContext
    from treejcode.memory import MemoryCoordinator, MemoryStore
    from treejcode.session import SessionManager

    now = 1_700_000_000_000
    security = SecurityConfig(global_config_dir=tmp_path / "global", sandbox_mode="off")
    manager = SessionManager(tmp_path, security, SessionConfig(), clock=lambda: now)
    original = await manager.create_session()
    await original.append_message(Message.user_text("old"))
    usage = TokenUsage(input_tokens=10, output_tokens=12)
    await original.append_message(Message.assistant_text("answer"), usage)
    now += 86_400_000 * 2
    memory = MemoryCoordinator(FakeLLMClient(), MemoryStore(tmp_path, security, MemoryConfig()))
    agent, client = _make_agent(tmp_path, [], memory_coordinator=memory, session_manager=manager)
    prompt = PromptContext(tmp_path, "default", "plan.md", 0)
    compactor = agent._compactor
    provider = compactor.providers[0]
    context = PostCompactContext(tmp_path, (), compactor.thresholds)
    (tmp_path / "file").write_text("old file")
    compactor.file_tracker.record_tool_access(
        "ReadFile", {"path": "file"}, ToolContext(tmp_path), is_error=False
    )
    assert await provider.collect(context)
    compactor.consecutive_failures = 100
    compactor.token_tracker.record_api_usage(TokenUsage(input_tokens=99999), 0)
    events = await agent.resume_session(original.session_id)
    assert "hours ago" in events[0].message
    assert not await provider.collect(context)
    assert not agent.compaction_circuit_open and 0 < agent.estimated_context_tokens < 99999
    assert memory.prompt_provider.get_reminders(prompt)[0].source == "stale_session"
    snapshot = await agent.get_status_snapshot()
    assert snapshot.session_path == original.path and snapshot.total_usage == usage
    assert snapshot.message_count == 2 and snapshot.memory_count == 0
    assert snapshot.cwd == tmp_path and snapshot.session_persisted
    compactor.file_tracker.record_tool_access(
        "ReadFile", {"path": "file"}, ToolContext(tmp_path), is_error=False
    )
    assert await provider.collect(context)
    new = await agent.new_session()
    assert new != original.session_id and agent.session_id == new
    assert not await provider.collect(context)
    assert not agent.conversation.messages and agent.conversation.total_usage == TokenUsage()
    assert agent.estimated_context_tokens == 0
    assert not memory.prompt_provider.get_reminders(prompt)
    assert len(await agent.list_sessions()) == 2
    with pytest.raises(ValueError, match="active session"):
        await agent.delete_session(new)
    assert await agent.delete_session(original.session_id)
    assert not await agent.delete_session(original.session_id)
    assert not client.requests


async def test_failed_switch_preserves_active_session(tmp_path, monkeypatch):
    from treejcode.config import SessionConfig
    from treejcode.session import InvalidSessionIdError, SessionManager

    manager = SessionManager(tmp_path, SecurityConfig(), SessionConfig())
    agent, _ = _make_agent(tmp_path, [_FOLLOWUP], session_manager=manager)
    first = await agent.new_session()
    await _run(agent)
    before = agent.conversation.messages
    with pytest.raises(InvalidSessionIdError):
        await agent.resume_session("../invalid")
    with pytest.raises(FileNotFoundError):
        await agent.resume_session("20000101-120000-abcd")

    async def fail(**kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(manager, "create_session", fail)
    with pytest.raises(OSError, match="disk full"):
        await agent.new_session()
    assert agent.session_id == first and agent.conversation.messages == before


@pytest.mark.parametrize(
    ("turns", "length", "strategy"), [(1, 40000, "deterministic_trim"), (12, 1400, "llm_summary")]
)
async def test_runtime_recovery_compacts_and_reports_damage(tmp_path, turns, length, strategy):
    from treejcode.config import SessionConfig
    from treejcode.session import SessionManager

    manager = SessionManager(tmp_path, SecurityConfig(), SessionConfig())
    old = await manager.create_session()
    for _ in range(turns):
        await old.append_message(Message.user_text("x" * length))
        await old.append_message(Message.assistant_text("answer"))
    with old.path.open("a") as stream:
        stream.write("broken\n")
    agent, client = _make_agent(
        tmp_path,
        [[TextDeltaEvent(delta="<summary>restored tasks</summary>"), _DONE]],
        context_window_tokens=6000,
        session_manager=manager,
    )
    await agent.new_session()
    events = await agent.resume_session(old.session_id)
    assert [e.type for e in events] == ["session_notice", "compaction_complete"]
    assert "corrupted" in events[0].message
    assert events[1].strategy == strategy
    assert not await agent.initialize_session()
    if strategy == "llm_summary":
        assert "restored tasks" in agent.conversation.messages[0].text_content()
        assert len(client.requests) == 1
    else:
        assert not client.requests


async def test_command_guards_and_ephemeral_sessions(tmp_path):
    agent, _ = _make_agent(tmp_path, [_FOLLOWUP], config=AgentConfig(mode="acceptEdits"))
    old = agent.session_id
    assert not agent.session_persistence_enabled and not agent.memory_enabled
    assert await agent.new_session() != old
    for call in (
        agent.list_sessions,
        lambda: agent.resume_session(old),
        lambda: agent.delete_session(old),
    ):
        with pytest.raises(RuntimeError, match="--no-session"):
            await call()
    with pytest.raises(RuntimeError, match="Memory system is disabled"):
        await agent.list_memories()
    assert agent.enter_plan_mode() and not agent.enter_plan_mode()
    assert agent.exit_plan_mode() == "acceptEdits"
    async with aclosing(agent.run("work")) as stream:
        await anext(stream)
        for action in (agent.enter_plan_mode, agent.exit_plan_mode):
            with pytest.raises(RuntimeError, match="running"):
                action()
        for call in (
            agent.new_session,
            agent.list_sessions,
            lambda: agent.resume_session(old),
            lambda: agent.delete_session(old),
            lambda: agent.add_local_allow_rule("ReadFile"),
        ):
            with pytest.raises(RuntimeError, match="running"):
                await call()
    signal = asyncio.Event()
    signal.set()
    with pytest.raises(asyncio.CancelledError):
        await agent.compact(cancel_event=signal)
    assert not agent.is_running


async def test_command_rules_memory_and_mcp_snapshot(tmp_path, monkeypatch):
    from treejcode.config import MemoryConfig
    from treejcode.core import PromptContext
    from treejcode.mcp.manager import MCPManager
    from treejcode.memory import MemoryCoordinator, MemoryEntry, MemoryStore

    directory = tmp_path / "global"
    directory.mkdir()
    (directory / "config.yaml").write_text(
        "mcp_servers:\n  demo: {command: unused, enabled: false}"
    )
    security = SecurityConfig(global_config_dir=directory, sandbox_mode="off")
    store = MemoryStore(tmp_path, security, MemoryConfig())
    memory = MemoryCoordinator(FakeLLMClient(), store)
    registry = ToolRegistry()
    setup_default_tools(registry)
    registry.disable("Bash")
    agent, client = _make_agent(
        tmp_path,
        [],
        registry=registry,
        mcp_manager=MCPManager(tmp_path, security),
        memory_coordinator=memory,
    )
    await agent.init_mcp()
    snapshot = await agent.get_status_snapshot()
    assert (snapshot.enabled_tools_count, snapshot.registered_tools_count) == (9, 18)
    assert snapshot.mcp_servers[0].name == "demo"
    rule = await agent.add_local_allow_rule("Bash(pytest *)")
    assert await agent.list_permission_rules() == (rule,)
    entry = MemoryEntry(
        filename="manual.md", name="tea", description="tea", body="tea", type="user"
    )
    prompt = PromptContext(tmp_path, agent.mode, agent.plan_file, 0)
    assert (await agent.upsert_memory(entry)).added == ("manual.md",)
    assert await agent.read_memory("manual.md") == entry
    assert "manual.md" in memory.prompt_provider.get_reminders(prompt)[0].content
    assert (await agent.get_status_snapshot()).memory_count == 1
    assert await agent.delete_memory("manual.md")
    assert not memory.prompt_provider.get_reminders(prompt)

    def fail():
        raise OSError

    monkeypatch.setattr(store, "entries", fail)
    assert (await agent.get_status_snapshot()).memory_count is None
    assert not client.requests
    await agent.aclose()
