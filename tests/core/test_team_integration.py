import asyncio
from pathlib import Path

import pytest

from multiagent.test_integration import answer, calls, collect, create
from treejcode.config import SessionConfig, SubAgentConfig, TeamConfig
from treejcode.llm.base import ErrorEvent
from treejcode.llm.fake import FakeLLMClient
from treejcode.multiagent.filters import TEAM_ONLY_TOOLS, TEAMMATE_COLLAB_TOOLS
from treejcode.session import SessionManager
from treejcode.tools import ToolContext


def team_names(request):
    return {t["name"] for t in request.tools} & TEAM_ONLY_TOOLS


async def invoke(loop, tool, **params):
    result = await loop._registry.execute(tool, params, ToolContext(loop.cwd))
    assert not result.is_error, result.content
    return result


async def test_dynamic_and_ordinary(tmp_path):
    client = FakeLLMClient(
        [
            calls(("TeamCreate", {"name": "demo"})),
            calls(
                (
                    "Agent",
                    dict(subagent_type="general-purpose", prompt="work", description="review"),
                )
            ),
            answer("child"),
            calls(("TeamDelete", {})),
            answer("done"),
        ]
    )
    loop = create(tmp_path, client)
    events = await collect(loop)
    assert events[-1].final_text == "done"
    assert [e.kind for e in events if e.type == "team"] == ["team_created", "team_deleted"]
    assert [team_names(r) for r in client.requests] == [
        {"TeamCreate"},
        TEAM_ONLY_TOOLS,
        set(),
        TEAM_ONLY_TOOLS,
        {"TeamCreate"},
    ]
    await loop.aclose()
    disabled = create(tmp_path, FakeLLMClient(), team_config=TeamConfig(enabled=False))
    assert not disabled.team_manager and not disabled._registry.get("TeamCreate")
    await disabled.aclose()


async def test_peer_worktree_history_and_retry(git_repo):
    root, _ = git_repo
    events = []
    bob = asyncio.Event()
    alice = asyncio.Event()

    def listener(event):
        events.append(event)
        if event.type == "team" and event.kind == "member_idle":
            (bob if event.member_name == "bob" else alice).set()

    client = FakeLLMClient(
        [
            answer("my first answer"),
            calls(
                ("TaskUpdate", dict(task_id="T1", claim=True)),
                ("SendMessage", dict(to="bob", message="peer-ping")),
            ),
            answer("finished"),
            answer("finished"),
            [ErrorEvent(message="retry")],
            answer("ok"),
            answer("later"),
        ]
    )
    loop = create(
        root,
        client,
        on_background_event=listener,
        subagent_config=SubAgentConfig(fast_model="small"),
    )
    async with asyncio.timeout(6):
        await invoke(loop, "TeamCreate", name="demo")
        await invoke(loop, "TaskCreate", title="job")
        await invoke(loop, "TeamSpawn", name="bob", prompt="remember me", subagent_type="Explore")
        await bob.wait()
        bob.clear()
        first = client.requests[0]
        assert first.model == "small"
        assert {t["name"] for t in first.tools} == TEAMMATE_COLLAB_TOOLS | {
            "Glob",
            "Grep",
            "ReadFile",
        }
        spawn = await invoke(
            loop, "TeamSpawn", name="alice", prompt="coordinate", isolation="worktree"
        )
        path = Path(spawn.metadata["worktree_path"])
        await alice.wait()
        await bob.wait()
        assert len(client.requests) == 4
        assert loop.team_manager.board.get_task("T1").owner == "alice"
        assert (root / ".treejcode/teams/demo/tasks.json").exists()
        assert "<worktree-context>" in str(client.requests[1].messages)
        assert f"Working directory: {path}" in client.requests[1].system_prompt
        assert all(team_names(r) == TEAMMATE_COLLAB_TOOLS for r in client.requests)
        wake = next(r for r in client.requests if "peer-ping" in r.messages[-1].text_content())
        assert "my first answer" in str(wake.messages) and "remember me" in str(wake.messages)
        assert loop.conversation.total_usage.input_tokens == 6
        assert (await loop.get_status_snapshot()).team_idle_count == 2
        assert (await collect(loop))[-1].finish_reason == "error"
        await collect(loop)
        await collect(loop)
        assert ["<team-updates>" in str(r.messages) for r in client.requests[-3:]] == [
            True,
            True,
            False,
        ]
        (path / "modified").write_text("preserve")
        report = await loop.stop_teammate("alice")
        assert str(path) in report and spawn.metadata["worktree_branch"] in report
        assert loop.team_manager.board.get_task("T1").owner is None
        await loop.disband_team()
        assert not client.closed and path.exists()
        await loop.aclose()


@pytest.mark.parametrize("action", ["new", "resume", "close"])
async def test_teardown_and_sandbox(tmp_path, action):
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def hold():
        try:
            started.set()
            await asyncio.Event().wait()
            yield
        finally:
            stopped.set()

    client = FakeLLMClient([hold(), answer("next")])
    loop = create(tmp_path, client)
    sessions = SessionManager(tmp_path, loop._security_config, SessionConfig())
    loop._session_manager = sessions
    sid = await loop.new_session()
    await invoke(loop, "TeamCreate", name="demo")
    await invoke(loop, "TeamSpawn", name="a", prompt="go")
    await asyncio.wait_for(started.wait(), 2)
    with pytest.raises(RuntimeError):
        await loop.set_sandbox_mode("off")
    if action == "close":
        await loop.aclose()
    elif action == "new":
        await loop.new_session()
    else:
        assert not any(e.type == "team" for e in await loop.resume_session(sid))
    assert stopped.is_set() and not loop.team_manager.info
    assert not loop._registry.is_enabled("TeamSpawn")
    if action != "close":
        assert not any(e.type == "team" for e in await collect(loop))
        await loop.aclose()


async def test_wait_same_turn(tmp_path):
    release = asyncio.Event()
    started = asyncio.Event()

    async def hold():
        started.set()
        await release.wait()
        for e in answer("only once"):
            yield e

    client = FakeLLMClient([hold(), calls(("TeamWait", {"target": "a"})), answer("done")])
    loop = create(tmp_path, client)
    await invoke(loop, "TeamCreate", name="demo")
    await invoke(loop, "TeamSpawn", name="a", prompt="go")
    async with asyncio.timeout(3):
        await started.wait()
        async for e in loop.run("wait"):
            if e.type == "tool_use_start":
                release.set()
    assert "only once" in str(client.requests[-1].messages)
    assert "<team-updates>" not in str(client.requests[-1].messages)
    await loop.aclose()


async def test_midturn_message_and_child_security(tmp_path):
    started = asyncio.Event()
    release = asyncio.Event()

    async def first():
        started.set()
        await release.wait()
        for event in calls(
            ("WriteFile", dict(path=".treejcode/agents/a.md", content="x")),
            ("TeamCreate", dict(name="nested")),
            ("Agent", dict(prompt="go", description="nest")),
        ):
            yield event

    client = FakeLLMClient([first(), answer("done")])
    loop = create(tmp_path, client)
    await invoke(loop, "TeamCreate", name="demo")
    await invoke(loop, "TeamSpawn", name="a", prompt="go")
    async with asyncio.timeout(3):
        await started.wait()
        await invoke(loop, "SendMessage", to="a", message="during")
        release.set()
        result = await loop.team_manager.wait(timeout_seconds=2)
        assert result.messages[0].kind == "idle_notice"
    assert len(client.requests) == 2
    last = client.requests[-1].messages[-1]
    assert "during" in last.text_content()
    assert all(b.is_error for b in last.content if b.type == "tool_result")
    assert not (tmp_path / ".treejcode/agents/a.md").exists()
    assert loop.team_manager.members[0].wake_count == 0
    await loop.aclose()


async def test_esc_wait(tmp_path):
    started = asyncio.Event()

    async def hold():
        started.set()
        await asyncio.Event().wait()
        yield

    cancel = asyncio.Event()
    loop = create(tmp_path, FakeLLMClient([hold(), calls(("TeamWait", {}))]))
    await invoke(loop, "TeamCreate", name="demo")
    await invoke(loop, "TeamSpawn", name="a", prompt="go")
    async with asyncio.timeout(3):
        await started.wait()
        async for event in loop.run("wait", cancel_event=cancel):
            if event.type == "tool_use_start":
                cancel.set()
    assert event.finish_reason == "cancelled"
    await loop.aclose()


async def test_cancel_during_checkout_is_drained(git_repo, monkeypatch):
    from treejcode.config import SecurityConfig
    from treejcode.worktree import WorktreeManager

    root, _ = git_repo
    manager = WorktreeManager(root, SecurityConfig(global_config_dir=root.parent / "global"))
    allocated = asyncio.Event()
    release = asyncio.Event()
    original = manager.create_team_worktree

    async def allocate(*args, **kwargs):
        wt = await original(*args, **kwargs)
        allocated.set()
        await release.wait()
        return wt

    monkeypatch.setattr(manager, "create_team_worktree", allocate)
    loop = create(root, FakeLLMClient(), worktree_manager=manager)
    await invoke(loop, "TeamCreate", name="demo")
    spawn = asyncio.create_task(
        invoke(loop, "TeamSpawn", name="alice", prompt="go", isolation="worktree")
    )
    await asyncio.wait_for(allocated.wait(), 3)
    spawn.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await spawn
    assert not await manager.list_worktrees()
    assert not loop.team_manager.members
    await loop.aclose()


async def test_entering_plan_restricts_existing_members(tmp_path):
    client = FakeLLMClient(
        [answer("ready"), calls(("WriteFile", dict(path="ordinary", content="bad"))), answer("no")]
    )
    loop = create(tmp_path, client)
    await loop.add_local_allow_rule("WriteFile(*)")
    await invoke(loop, "TeamCreate", name="demo")
    await invoke(loop, "TeamSpawn", name="a", prompt="go")
    await loop.team_manager.wait(timeout_seconds=2)
    loop.enter_plan_mode()
    await invoke(loop, "SendMessage", to="a", message="next")
    result = await loop.team_manager.wait(timeout_seconds=2)
    assert result.messages[0].kind == "idle_notice"
    assert not (tmp_path / "ordinary").exists()
    assert not {"WriteFile", "Bash"} & {t["name"] for t in client.requests[1].tools}
    await loop.aclose()


async def test_wait_has_own_timeout(tmp_path):
    from treejcode.config import AgentConfig

    started = asyncio.Event()

    async def hold():
        started.set()
        await asyncio.Event().wait()
        yield

    loop = create(
        tmp_path,
        FakeLLMClient([hold(), calls(("TeamWait", {"timeout_seconds": 0.1})), answer("done")]),
        config=AgentConfig(tool_timeout_seconds=0.01),
    )
    await invoke(loop, "TeamCreate", name="demo")
    await invoke(loop, "TeamSpawn", name="a", prompt="go")
    await asyncio.wait_for(started.wait(), 2)
    events = await collect(loop)
    result = next(e for e in events if e.type == "tool_result")
    assert not result.is_error and '"timed_out": true' in result.content
    await loop.aclose()


async def test_teardown_keeps_checkout_on_io_error(git_repo, monkeypatch):
    root, _ = git_repo
    loop = create(root, FakeLLMClient([answer("done")]))
    await invoke(loop, "TeamCreate", name="demo")
    spawn = await invoke(loop, "TeamSpawn", name="alice", prompt="go", isolation="worktree")
    path = Path(spawn.metadata["worktree_path"])
    await loop.team_manager.wait(timeout_seconds=2)

    async def unavailable(*args, **kwargs):
        raise OSError("git unavailable")

    monkeypatch.setattr(loop._worktree_manager, "auto_cleanup", unavailable)
    report = await loop.disband_team()
    assert str(path) in report and path.exists() and "git unavailable" in report
    assert not loop.team_manager.members
    await loop.remove_worktree(spawn.metadata["worktree_name"])
    await loop.aclose()
