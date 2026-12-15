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
