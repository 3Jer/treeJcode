import asyncio

import pytest
import yaml

from treejcode.config import AgentConfig, MemoryConfig, SecurityConfig, SessionConfig
from treejcode.core import AgentLoop, EnvironmentContext
from treejcode.hooks import HookEngine
from treejcode.llm.base import MessageDoneEvent, TextDeltaEvent, ToolUseEvent
from treejcode.llm.fake import FakeLLMClient
from treejcode.session import SessionManager
from treejcode.session.manager import ConversationManager
from treejcode.tools import ToolContext, ToolRegistry, setup_default_tools


def config(path):
    return SecurityConfig(global_config_dir=path / "user", sandbox_mode="off")


def write(path, entries):
    file = path / ".treejcode/config.yaml"
    file.parent.mkdir(exist_ok=True)
    file.write_text(yaml.safe_dump({"hooks": entries}))
    return file


def hook(event, prompt="$EVENT", kind="agent", **flags):
    return dict(event=event, action={"type": kind, "prompt": prompt}, **flags)


def answer(text="ok", stop="end_turn"):
    return [TextDeltaEvent(delta=text), MessageDoneEvent(stop_reason=stop)]


def tools(*items):
    return [
        *[
            ToolUseEvent(id=str(i), name=n, input=p, block_index=i)
            for i, (n, p) in enumerate(items)
        ],
        MessageDoneEvent(stop_reason="tool_use"),
    ]


class Recorder:
    def __init__(self):
        self.calls = []

    async def run(self, prompt, ctx, *, timeout_seconds):
        self.calls.append(ctx)
        ctx.tool_args.clear()
        return prompt


def create(path, scripts, **kwargs):
    client = FakeLLMClient(scripts)
    registry = setup_default_tools(ToolRegistry())
    agent = AgentLoop(
        client,
        ConversationManager(),
        registry,
        ToolContext(path),
        security_config=config(path),
        environment=EnvironmentContext(path, "test", "2026-12-14"),
        **kwargs,
    )
    return agent, client, registry


async def collect(agent, **kwargs):
    return [event async for event in agent.run("hello", **kwargs)]


async def test_lifecycle(tmp_path):
    expected = [
        "startup",
        "session_start",
        "turn_start",
        "pre_send",
        "post_receive",
        "pre_tool_use",
        "post_tool_use",
        "pre_send",
        "post_receive",
        "turn_end",
        "compact",
        "session_end",
        "shutdown",
    ]
    write(tmp_path, [hook(e) for e in dict.fromkeys(expected)])
    recorder = Recorder()
    agent, client, _ = create(
        tmp_path, [tools(("ReadFile", {"path": "missing"})), answer()], agent_hook_runner=recorder
    )
    await agent.emit_startup()
    await agent.emit_startup()
    await agent.initialize_session()
    assert (await agent.get_status_snapshot()).hooks_count == 11
    events = await collect(agent)
    assert events[-1].finish_reason == "completed"
    assert recorder.calls[-1].event == "turn_end"
    await agent.compact()
    await agent.aclose()
    calls = recorder.calls
    events = [ctx.event for ctx in calls]
    assert events == expected
    assert calls[2].message == "hello" and calls[8].message == "ok"
    assert calls[5].file_path == "missing" and calls[6].tool_name == "ReadFile"
    assert calls[6].is_error and calls[6].tool_result
    assert calls[7].iteration == 2 and calls[10].message == "manual"


async def test_session_reminders(tmp_path):
    write(
        tmp_path,
        [
            hook("session_start", "prefix-$SESSION_ID", "prompt", once=True),
            hook("pre_send", "before-call", "prompt", once=True),
            hook("post_receive", "after-$MESSAGE", "prompt", once=True),
            hook("turn_start", "unconfigured"),
        ],
    )
    sessions = SessionManager(tmp_path, config(tmp_path), SessionConfig())
    active = await sessions.create_session()
    engine = HookEngine(tmp_path, config(tmp_path))
    agent, client, _ = create(
        tmp_path,
        [answer(str(i)) for i in range(5)],
        session_manager=sessions,
        active_session=active,
        hook_engine=engine,
    )
    assert agent.hook_engine is engine
    for _ in range(3):
        events = await collect(agent)
        assert any(e.type == "hook_execution" and e.status == "skipped" for e in events)
    new = await agent.new_session()
    await collect(agent)
    await agent.resume_session(active.session_id)
    await collect(agent)
    requests = [" ".join(m.text_content() for m in r.messages) for r in client.requests]
    assert ["before-call" in r for r in requests] == [True, False, False, True, True]
    assert ["after-0" in r for r in requests] == [False, True, False, False, False]
    for text, sid in zip(requests, [active.session_id] * 3 + [new, active.session_id], strict=True):
        assert text.count("prefix-") == 1 and f"prefix-{sid}" in text
    for text in (active.path.read_text(), repr(agent.conversation.messages)):
        assert all(
            s not in text
            for s in [
                "before-call",
                "after-0",
                "prefix-",
                "not configured",
                "hook_execution",
                "system-reminder",
            ]
        )


async def test_tool_gate(tmp_path):
    write(
        tmp_path,
        [
            hook("pre_tool_use"),
            hook(
                "pre_tool_use",
                "no $FILE_PATH",
                "prompt",
                id="block",
                reject=True,
                **{"if": "args.path == stop"},
            ),
            hook("post_tool_use"),
        ],
    )
    runner = Recorder()
    script = tools(
        ("WriteFile", {"path": "stop", "content": "secret"}),
        ("WriteFile", {"path": "deny", "content": "secret"}),
        ("WriteFile", {}),
        ("Unknown", {}),
        ("Bash", {"command": "true"}),
        ("ReadFile", {"path": "x"}),
        ("Glob", {"pattern": "*"}),
    )
    agent, _, registry = create(
        tmp_path,
        [script, answer()],
        agent_hook_runner=runner,
        static_allowed_tools=frozenset({"WriteFile", "ReadFile", "Glob", "Unknown"}),
        interactive_permissions=True,
    )
    registry.disable("Glob")
    prompts = []
    events = []
    async for event in agent.run("hello"):
        events.append(event)
        if event.type == "permission_request":
            prompts.append(event.params["path"])
            agent.respond_permission(event.request_id, "deny")
    assert prompts == ["deny"]
    assert [(c.event, c.file_path) for c in runner.calls] == [
        ("pre_tool_use", "stop"),
        ("pre_tool_use", "deny"),
        ("pre_tool_use", "x"),
        ("post_tool_use", "x"),
    ]
    assert any(
        e.type == "hook_execution" and e.status == "rejected" and e.message == "no stop"
        for e in events
    )
    assert any(
        e.type == "tool_result" and e.is_error and "rejected by hook 'block': no stop" in e.content
        for e in events
    )
    assert not (tmp_path / "stop").exists()


@pytest.mark.parametrize(
    "stop,reason", [("max_tokens", "max_tokens"), ("tool_use", "max_iterations")]
)
async def test_limits(tmp_path, stop, reason):
    write(tmp_path, [hook("turn_end")])
    runner = Recorder()
    script = answer(stop=stop) if stop == "max_tokens" else tools(("ReadFile", {"path": "x"}))
    agent, _, _ = create(
        tmp_path, [script], config=AgentConfig(max_iterations=1), agent_hook_runner=runner
    )
    assert (await collect(agent))[-1].finish_reason == reason
    assert [c.event for c in runner.calls] == ["turn_end"]


async def test_cancel(tmp_path):
    write(tmp_path, [hook("turn_start"), hook("turn_end")])
    cancel = asyncio.Event()
    calls = []

    class Cancel:
        async def run(self, prompt, ctx, *, timeout_seconds):
            calls.append(ctx.event)
            cancel.set()
            await asyncio.Event().wait()

    agent, _, _ = create(tmp_path, [answer()], agent_hook_runner=Cancel())
    events = await asyncio.wait_for(collect(agent, cancel_event=cancel), 2)
    assert events[-1].finish_reason == "cancelled"
    assert calls == ["turn_start"] and not agent.conversation.messages


async def test_children(tmp_path):
    from treejcode.memory.consolidator import MemoryConsolidator
    from treejcode.memory.store import MemoryStore

    write(tmp_path, [hook("pre_send", "main-only", "prompt")])
    skill = tmp_path / ".treejcode/skills/demo.md"
    skill.parent.mkdir()
    skill.write_text("---\nname: demo\ndescription: test\nmode: fork\n---\nhello")
    agent, client, _ = create(tmp_path, [answer(), answer()])
    await agent.initialize_session()
    events = [e async for e in agent.run_skill("demo")]
    assert events[-1].finish_reason == "completed"
    worker = MemoryConsolidator(
        client,
        MemoryStore(tmp_path, config(tmp_path), MemoryConfig()),
        SessionManager(tmp_path, config(tmp_path), SessionConfig()),
    )
    assert await worker._worker()
    assert len(client.requests) == 2 and "main-only" not in repr(client.requests)


async def test_compaction_callback(tmp_path):
    from treejcode.config import CompactionConfig
    from treejcode.core import AssembledPrompt, ContextCompactor
    from treejcode.core._cancellation import Cancellation

    calls = []

    async def callback(trigger):
        calls.append(trigger)
        if trigger == "auto":
            raise asyncio.CancelledError
        raise ValueError("ignore")

    compactor = ContextCompactor(
        FakeLLMClient(),
        ConversationManager(),
        cwd=tmp_path,
        config=CompactionConfig(),
        context_window_tokens=200000,
        pre_compact=callback,
    )
    async with Cancellation(None) as cancellation:
        prompt = AssembledPrompt("", ())
        await compactor.compact(prompt, "emergency", cancellation)
        with pytest.raises(asyncio.CancelledError):
            await compactor.compact(prompt, "auto", cancellation)
    assert calls == ["emergency", "auto"]


async def test_hooks_command(tmp_path, ui):
    from treejcode.commands import CommandDispatcher, create_default_registry, parse_command

    agent, client, _ = create(tmp_path, [])
    registry = create_default_registry()
    path = tmp_path / ".treejcode/skills/hooks.md"
    path.parent.mkdir(parents=True)
    path.write_text("---\nname: hooks\ndescription: conflict\n---\nbody")
    await agent.init_skills(registry)
    await agent.initialize_session()
    assert registry.find("hooks").source == "builtin"

    async def dispatch(text):
        await CommandDispatcher(registry).dispatch(parse_command(text), agent=agent, ui=ui)
        return ui.notices[-1][0]

    assert "暂无已配置的 Hook。" in await dispatch("/hooks")
    write(
        tmp_path,
        [
            hook("startup", enabled=False, once=True, id="quiet", **{"async": True}),
            hook("error"),
            dict(
                event="pre_tool_use",
                action={"type": "command", "command": "exit 1", "reject_on_nonzero": True},
                id="guard",
            ),
        ],
    )
    reload = await dispatch("/hooks reload")
    assert "2" in reload and "error" in reload
    listing = await dispatch("/hooks list")
    assert all(
        s in listing
        for s in [
            "quiet",
            "[once]",
            "[disabled]",
            "[async]",
            "guard",
            "[reject_on_nonzero]",
            "error",
        ]
    )
    assert "Hooks: 2" in await dispatch("/status")
    assert "exit 1" in await dispatch("/hooks show guard")
    await dispatch("/hooks show missing")
    assert ui.notices[-1][1] == "warning"
    for text in ("/hooks show", "/hooks unknown"):
        assert "/hooks [list|show <id>|reload]" in await dispatch(text)
    assert not client.requests


async def test_failed_auto_compaction_preserves_unsent_reminders(tmp_path):
    from treejcode.config import CompactionConfig
    from treejcode.llm.base import ErrorEvent, UsageEvent
    from treejcode.session.models import TokenUsage

    write(tmp_path, [hook("compact", "compact-notice", "prompt", once=True)])
    first = [
        TextDeltaEvent(delta="z" * 2500),
        UsageEvent(usage=TokenUsage(input_tokens=130000)),
        MessageDoneEvent(),
    ]
    agent, client, _ = create(
        tmp_path,
        [first, [ErrorEvent(message="offline")], answer(), answer()],
        context_window_tokens=160000,
        compaction_config=CompactionConfig(keep_recent_tokens=512),
    )
    await collect(agent)
    events = await collect(agent)
    assert any(e.type == "compaction_failed" for e in events)
    await collect(agent)
    assert "compact-notice" in repr(client.requests[2:])


async def test_cancel_post_hook_keeps_completed_tool_result(tmp_path):
    write(tmp_path, [hook("post_tool_use")])
    cancel = asyncio.Event()
    completed = []

    class Cancel:
        async def run(self, prompt, ctx, *, timeout_seconds):
            completed.append(ctx.tool_result)
            cancel.set()
            await asyncio.Event().wait()

    agent, _, _ = create(
        tmp_path,
        [tools(("WriteFile", {"path": "proof", "content": "done"}))],
        config=AgentConfig(mode="acceptEdits"),
        agent_hook_runner=Cancel(),
    )
    events = await asyncio.wait_for(collect(agent, cancel_event=cancel), 2)
    assert events[-1].finish_reason == "cancelled"
    assert (tmp_path / "proof").read_text() == "done"
    result = agent.conversation.messages[2].content[0]
    assert result.content == completed[0] and not result.is_error


async def test_explicit_id_matching_generated_id(tmp_path, ui):
    from treejcode.commands import CommandDispatcher, create_default_registry, parse_command

    write(
        tmp_path,
        [
            hook("startup", "generated", "prompt", once=True),
            hook("startup", "explicit", "prompt", once=True, id="project:0"),
        ],
    )
    calls = []
    engine = HookEngine(tmp_path, config(tmp_path), on_execution=calls.append)
    agent, _, _ = create(tmp_path, [], hook_engine=engine)
    await agent.emit_startup()
    assert [c.output for c in calls] == ["generated", "explicit"]
    assert agent.hook_warnings()
    await CommandDispatcher(create_default_registry()).dispatch(
        parse_command("/hooks show project:0"), agent=agent, ui=ui
    )
    assert all(s in ui.notices[-1][0] for s in ("generated", "explicit"))


async def test_failed_turn_consumes_sent_suffix(tmp_path):
    from treejcode.llm.base import ErrorEvent

    write(tmp_path, [hook("pre_send", "one-request-only", "prompt", once=True)])
    agent, client, _ = create(tmp_path, [[ErrorEvent(message="offline")], answer()])
    assert (await collect(agent))[-1].finish_reason == "error"
    await collect(agent)
    assert "one-request-only" in client.requests[0].messages[-1].text_content()
    assert "one-request-only" not in client.requests[1].messages[-1].text_content()


async def test_registry_short_circuit_skips_post_hook(tmp_path):
    from treejcode.tools import ToolResult

    async def block(tool, params, ctx, call_next):
        return ToolResult(content="blocked in registry", is_error=True)

    write(tmp_path, [hook("pre_tool_use"), hook("post_tool_use")])
    runner = Recorder()
    agent, _, registry = create(
        tmp_path, [tools(("ReadFile", {"path": "missing"})), answer()], agent_hook_runner=runner
    )
    registry.add_middleware(block)
    events = await collect(agent)
    assert any(e.type == "tool_result" and e.content == "blocked in registry" for e in events)
    assert [c.event for c in runner.calls] == ["pre_tool_use"]
