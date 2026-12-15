import asyncio

import pytest

from treejcode.multiagent.team.models import TeamError


async def test_lifecycle_wait(team):
    m, r = team
    await m.spawn("a", "go")
    await m.spawn("b", "go", permission_mode="plan")
    assert r.children["a"].spec.permission_mode == "dontAsk"
    assert r.children["b"].spec.permission_mode == "plan"
    with pytest.raises(TeamError):
        await m.spawn("c", "go")
    with pytest.raises(TeamError):
        await m.delete_team()
    await m.send_message("a", "lead", "progress")
    assert (await m.wait(target="b", timeout_seconds=0.1)).timed_out
    assert (await m.wait(target="a")).messages[0].content == "progress"
    assert len(m.lead_reminder_provider.get_reminders(None)) == 1
    cancel = asyncio.Event()
    waiter = asyncio.create_task(m.wait(cancel_event=cancel))
    await asyncio.sleep(0)
    cancel.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(waiter, 1)
    await m.delete_team(force=True)
    assert all(child.closed for child in r.children.values())
    assert not m.lead_reminder_provider.get_reminders(None)


async def test_spawn_policy(team):
    m, r = team
    for kwargs in (
        dict(permission_mode="bypassPermissions"),
        dict(permission_mode="acceptEdits"),
        dict(parent_mode="plan", isolation="worktree"),
        dict(subagent_type="unknown"),
    ):
        with pytest.raises(TeamError):
            await m.spawn("a", "go", **kwargs)
    info = await m.spawn("a", "go", parent_mode="plan", max_turns=400)
    assert info.permission_mode == "plan"
    assert r.children["a"].spec.max_turns_per_wake == 40


async def test_symlink_escape(team, tmp_path):
    m, _ = team
    await m.delete_team()
    (tmp_path / ".treejcode/teams/bad").symlink_to(tmp_path)
    with pytest.raises(TeamError):
        await m.create_team("bad")
    assert not (tmp_path / "tasks.json").exists()


async def test_failed_member_can_be_respawned_before_audit_finishes(team, monkeypatch):
    import threading

    m, r = team
    await m.spawn("a", "go")
    release = threading.Event()

    def hold(messages):
        release.wait(2)

    monkeypatch.setattr(m.bus, "_append", hold)
    r.children["a"].finish.put_nowait(RuntimeError("fail"))
    try:
        result = await m.wait(timeout_seconds=1)
        assert result.messages[0].kind == "error_notice"
        await m.spawn("a", "retry")
        assert [member.name for member in m.members] == ["a"]
    finally:
        release.set()
    await m.aclose()
    assert not [task for task in asyncio.all_tasks() if task.get_name() == "teammate:a"]


async def test_queued_wake_counts_as_working(team):
    m, r = team
    await m.spawn("a", "go")
    r.children["a"].finish.put_nowait("one")
    await m.wait(timeout_seconds=1)
    # Delivery is synchronous. The recipient hasn't switched back from its idle wait yet.
    m.bus._path = None
    await m.send_message("lead", "a", "wake")
    assert m.working_count == 1
    with pytest.raises(TeamError):
        await m.delete_team()


@pytest.mark.parametrize("audit", [True, False])
async def test_replaced_parent_directory_cannot_redirect_write(team, tmp_path, monkeypatch, audit):
    import os

    m, _ = team
    root = m.info.root_dir
    outside = tmp_path / "outside"
    outside.mkdir()
    original = os.open

    def swap(path, flags, *args, **kwargs):
        if flags & os.O_CREAT and not root.is_symlink():
            root.rename(root.with_name("moved"))
            root.symlink_to(outside)
        return original(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", swap)
    if audit:
        m.bus.register("a")
        await m.bus.send("a", "lead", "ping")
        assert m.bus.peek_unread("lead")[0].content == "ping"
    else:
        await m.board.create_task(title="check")
    assert not list(outside.iterdir())
    assert root.is_symlink()


async def test_listener_cannot_kill_member(team):
    m, r = team

    def fail(event):
        raise ValueError("renderer unavailable")

    m.on_event = fail
    await m.spawn("a", "go")
    r.children["a"].finish.put_nowait("done")
    assert (await m.wait(timeout_seconds=1)).messages[0].kind == "idle_notice"
    await m.delete_team()
    assert not m.info


async def test_wait_for_retired_member(team):
    m, r = team
    await m.spawn("a", "go")
    r.children["a"].finish.put_nowait(RuntimeError("failure"))
    await asyncio.wait_for(m._sessions["a"].task, 1)
    assert not m.members
    assert (await m.wait(target="a")).messages[0].kind == "error_notice"


async def test_cleanup_reports_branch_only(team, tmp_path):
    from types import SimpleNamespace

    from treejcode.worktree import WorktreeCleanupResult

    m, _ = team

    async def cleanup(*args, **kwargs):
        return WorktreeCleanupResult("wt", True, branch="kept", reason="branch retained")

    m.worktrees = SimpleNamespace(auto_cleanup=cleanup)
    wt = SimpleNamespace(name="wt", branch="kept", base_commit="sha", path=tmp_path / "gone")
    report = await m._cleanup("a", wt)
    assert "kept" in report and "gone" not in report


async def test_wait_returns_on_roster_change(team):
    m, _ = team
    await m.spawn("a", "go")
    await m.spawn("b", "go")
    waiting = asyncio.create_task(m.wait(timeout_seconds=0.4))
    await asyncio.sleep(0)
    await m.stop("a")
    result = await waiting
    assert not result.timed_out and result.working_members == ("b",)
