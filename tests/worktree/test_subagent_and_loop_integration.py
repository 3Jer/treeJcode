import asyncio
from pathlib import Path

from treejcode.config import AgentConfig, SecurityConfig, SessionConfig, WorktreeConfig
from treejcode.core import AgentLoop
from treejcode.llm.base import MessageDoneEvent, ToolUseEvent
from treejcode.llm.fake import FakeLLMClient
from treejcode.session import SessionManager
from treejcode.session.manager import ConversationManager
from treejcode.tools import ToolContext, ToolRegistry, setup_default_tools
from treejcode.worktree import WorktreeManager


def make_loop(root, client=None, mode="default", **kwargs):
    return AgentLoop(
        client or FakeLLMClient(),
        ConversationManager(),
        setup_default_tools(ToolRegistry()),
        ToolContext(root),
        security_config=SecurityConfig(
            sandbox_mode="off", global_config_dir=root.parent / "global"
        ),
        config=AgentConfig(mode=mode),
        **kwargs,
    )


async def test_workspace(git_repo):
    root, _ = git_repo
    (root / "vendor").mkdir()
    (root / "vendor" / "dep").write_text("read-only dep")
    cwd = Path.cwd()
    client = FakeLLMClient(
        [
            [MessageDoneEvent()],
            [
                ToolUseEvent(id="r", name="ReadFile", input={"path": "vendor/dep"}),
                MessageDoneEvent(),
            ],
            [MessageDoneEvent()],
        ]
    )
    loop = make_loop(root, client, worktree_config=WorktreeConfig(stale_days=0))
    _ = [event async for event in loop.run("before")]
    assert loop._stale_cleanup_task is None
    assert (await loop._rule_store()).cwd == root
    tracker = loop._compactor.file_tracker
    tracker.record_tool_access("ReadFile", dict(path="shared"), ToolContext(root), is_error=False)
    assert tracker.recent_paths(1)
    wt = await loop.create_worktree("demo")
    await loop.enter_worktree("demo")
    assert loop.cwd == wt.path and Path.cwd() == cwd
    assert (await loop._rule_store()).cwd == wt.path and not tracker.recent_paths(1)
    events = [event async for event in loop.run("after")]
    assert any(e.type == "tool_result" and "read-only dep" in e.content for e in events)
    assert f"Working directory: {wt.path}" in client.requests[-1].system_prompt
    assert wt.branch in str(client.requests[-1].messages[0])
    status = await loop.get_status_snapshot()
    assert status.active_worktree_name == "demo" and status.worktrees_count == 1
    await loop.exit_worktree()
    assert loop.cwd == root and Path.cwd() == cwd and (await loop._rule_store()).cwd == root
    await loop.enter_worktree("demo")
    await loop.new_session()
    assert not loop.active_worktree_session and loop.cwd == root
    await loop.aclose()


async def test_resume(git_repo):
    root, git = git_repo
    sessions = SessionManager(root, SecurityConfig(), SessionConfig())
    loop = make_loop(root, session_manager=sessions)
    sid = await loop.new_session()
    wt = await loop.create_worktree("demo")
    await loop.enter_worktree("demo")
    await loop.aclose()
    active, recovered = await sessions.resume_session(sid)
    loop = make_loop(
        root, session_manager=sessions, active_session=active, recovered_session=recovered
    )
    notices = await loop.initialize_session()
    assert loop.cwd == wt.path and any("Resumed" in e.message for e in notices)
    await loop.aclose()
    loop = make_loop(root, session_manager=sessions)
    await loop.resume_session(sid)
    assert loop.cwd == wt.path
    await loop.aclose()
    await git(root, "worktree", "remove", str(wt.path))
    loop = make_loop(root, session_manager=sessions)
    events = await loop.resume_session(sid)
    assert loop.cwd == root and any(
        e.level == "warning" and "no longer" in e.message for e in events
    )
    await loop.aclose()


async def test_cleanup_task(git_repo, monkeypatch):
    root, _ = git_repo
    manager = WorktreeManager(root, SecurityConfig())
    entered = asyncio.Event()

    async def cleanup():
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(manager, "cleanup_stale_worktrees", cleanup)
    loop = make_loop(root, worktree_manager=manager)
    await asyncio.wait_for(loop.initialize_session(), 2)
    await asyncio.wait_for(entered.wait(), 2)
    task = loop._stale_cleanup_task
    await loop.initialize_session()
    assert task is loop._stale_cleanup_task
    await loop.aclose()
    assert task.done()


async def test_isolation(git_repo):
    from multiagent.test_integration import RoutedFake, answer, calls

    root, _ = git_repo
    agents = root / ".treejcode/agents"
    agents.mkdir(parents=True)
    (agents / "worker.md").write_text(
        "---\nname: worker\ndescription: edit\nisolation: worktree\n---\nedit"
    )
    barrier = asyncio.Barrier(2)

    async def write(label):
        await barrier.wait()
        for event in calls(("WriteFile", dict(path="shared", content=label))):
            yield event

    def route(messages):
        if len(messages) == 1:
            label = messages[0].text_content().splitlines()[-1]
            if label != "clean":
                return write(label)
        return answer("done")

    client = RoutedFake(route)
    loop = make_loop(root, client, mode="acceptEdits")
    await loop.initialize_session()
    manager = loop.subagent_manager
    assert manager.get_definition("worker").isolation == "worktree"
    params = dict(prompt="x", description="edit", subagent_type="worker")
    for options in [dict(parent_mode="plan"), dict(query_source="hook_agent")]:
        result = await manager.invoke(params, **options)
        assert result.is_error and "worktree" in result.content.lower()
    assert not await loop.list_worktrees()

    async def invoke(label):
        return await loop._registry.execute("Agent", {**params, "prompt": label}, ToolContext(root))

    async with asyncio.timeout(8):
        results = await asyncio.gather(invoke("one"), invoke("two"))
    for label, result in zip(("one", "two"), results, strict=True):
        assert not result.is_error, result.content
        path = Path(result.metadata["worktree_path"])
        assert (path / "shared").read_text() == label
        assert str(path) in result.content and result.metadata["worktree_branch"] in result.content
        assert any(
            f"Working directory: {path}" in r.system_prompt
            and "<worktree-context>" in r.messages[0].text_content()
            for r in client.requests
        )
    clean = await invoke("clean")
    assert clean.content == "done" and "worktree_path" not in clean.metadata
    assert len(await loop.list_worktrees()) == 2 and (root / "shared").read_text() == "initial"
    await loop.aclose()


async def test_worktree_fork(git_repo):
    from multiagent.test_integration import RoutedFake, answer, calls, collect, delegate
    from treejcode.core.prompt import PromptContext

    root, _ = git_repo

    def route(messages):
        if "<fork_boilerplate>" in messages[-1].text_content():
            return calls(("WriteFile", dict(path="shared", content="child")))
        if len(messages) == 1:
            return calls(delegate(isolation="worktree"))
        return answer("ok")

    client = RoutedFake(route)
    loop = make_loop(root, client, mode="acceptEdits", model_override="same", enable_teams=False)
    await collect(loop)
    manager = loop.subagent_manager
    (record,) = manager.list_records()
    outcome = await asyncio.wait_for(record.task, 5)
    parent = client.requests[0]
    child = next(
        r for r in client.requests if "<fork_boilerplate>" in r.messages[-1].text_content()
    )
    assert child.model == parent.model == "same" and child.system_prompt == parent.system_prompt
    assert child.tools == parent.tools and child.messages[:-2] == parent.messages
    assert child.messages[-2] == loop.conversation.messages[1]
    assert "<worktree-context>" in child.messages[-1].text_content()
    assert record.worktree_path and record.worktree_path == outcome.worktree_path
    assert (Path(record.worktree_path) / "shared").read_text() == "child"
    assert (root / "shared").read_text() == "initial"
    (notice,) = manager.reminder_provider.get_reminders(PromptContext(root, "default", "plan", 1))
    assert f"<worktree-path>{record.worktree_path}</worktree-path>" in notice.content
    assert f"<worktree-branch>{record.worktree_branch}</worktree-branch>" in notice.content
    result = await manager.get_task_output(record.task_id)
    assert result.metadata["worktree_path"] == record.worktree_path
    await loop.aclose()


async def test_cancelled_cleanup(git_repo):
    import pytest

    root, _ = git_repo
    started = asyncio.Event()

    async def wait():
        started.set()
        await asyncio.Event().wait()
        yield MessageDoneEvent()

    loop = make_loop(root, FakeLLMClient([wait()]))
    await loop.initialize_session()
    manager = loop.subagent_manager
    task = asyncio.create_task(
        manager.invoke(
            dict(description="wait", prompt="wait", subagent_type="Explore", isolation="worktree")
        )
    )
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not await loop.list_worktrees()
    await loop.aclose()


async def test_subagent_retains_commit_after_catalog_refresh(git_repo):
    from treejcode.llm.base import TextDeltaEvent

    root, git = git_repo

    async def script():
        (wt,) = await loop.list_worktrees()
        await git(wt.path, "switch", "--detach")
        assert not await loop.list_worktrees()
        await git(wt.path, "switch", wt.branch)
        await git(wt.path, "commit", "--allow-empty", "-m", "unique")
        yield TextDeltaEvent(delta="changed")
        yield MessageDoneEvent()

    loop = make_loop(root, FakeLLMClient([script()]))
    await loop.initialize_session()
    result = await loop.subagent_manager.invoke(
        dict(prompt="x", description="inspect", isolation="worktree", subagent_type="Explore")
    )
    assert "worktree_path" in result.metadata
    assert (Path(result.metadata["worktree_path"]) / "shared").exists()
    await loop.aclose()


async def test_background_cancellation_before_first_response(git_repo):
    root, _ = git_repo
    loop = make_loop(root)
    await loop.initialize_session()
    manager = loop.subagent_manager
    await manager.invoke(
        dict(
            prompt="wait",
            description="inspect",
            isolation="worktree",
            run_in_background=True,
            subagent_type="Explore",
        )
    )
    (record,) = manager.list_records()
    record.task.cancel()
    await asyncio.gather(record.task, return_exceptions=True)
    assert record.status == "cancelled" and not manager.running_count
    assert not await loop.list_worktrees()
    await loop.aclose()


async def test_branch_deletion_error_recovers_main_workspace(git_repo, monkeypatch):
    import pytest

    from treejcode.worktree import WorktreeError, git_ops

    root, git = git_repo
    loop = make_loop(root)
    wt = await loop.create_worktree("partial")
    await loop.enter_worktree(wt.name)
    run = git_ops._run_git

    async def fail_branch(cwd, *args, timeout):
        if args[0] == "branch":
            raise WorktreeError("cannot delete branch")
        return await run(cwd, *args, timeout=timeout)

    monkeypatch.setattr(git_ops, "_run_git", fail_branch)
    with pytest.raises(WorktreeError, match="branch"):
        await loop.exit_worktree(action="remove")
    assert not wt.path.exists() and loop.cwd == root and not loop.active_worktree_session
    assert await git(root, "branch", "--list", wt.branch)
    ephemeral = await loop._worktree_manager.create_ephemeral_worktree()
    result = await loop._worktree_manager.auto_cleanup(ephemeral.name)
    assert result.path is None and result.branch == ephemeral.branch
    await loop.aclose()
