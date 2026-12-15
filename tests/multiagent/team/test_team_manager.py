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
