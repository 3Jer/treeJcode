import asyncio

import pytest


async def test_team_commands(dispatch, agent, client):
    async def hold():
        await asyncio.Event().wait()
        yield

    client._responses.extend([hold(), hold()])
    m = agent.team_manager
    await m.create_team("demo", "review")
    await m.spawn("alice", "go")
    await m.board.create_task(title="one")
    await m.board.create_task(title="two", blocked_by=["T1"])
    await m.board.update_task("T1", caller="alice", claim=True)
    status = await dispatch("/team")
    assert status == await dispatch("/team status")
    assert all(
        part in status
        for part in (
            "demo",
            "review",
            "alice",
            "general-purpose",
            "working",
            "0/2",
            "tokens",
            "wake",
        )
    )
    assert "Team: demo" in await dispatch("/status")
    tasks = await dispatch("/team tasks")
    assert "T2" in tasks and "blocked" in tasks and "alice" in tasks
    assert "working" in await dispatch("/team disband")
    assert "T1" in await dispatch("/team stop alice")
    assert "ready" in await dispatch("/team tasks")
    await m.spawn("bob", "go")
    assert "demo" in await dispatch("/team disband --force")
    assert not m.info and not m.members
    assert "Team:" not in await dispatch("/status")
    assert "用法" in await dispatch("/team disband --discard")
    await agent.aclose()


@pytest.mark.parametrize("cmd", ["/clear", "/session new"])
async def test_team_clear(dispatch, persisted, cmd):
    m = persisted.team_manager
    await m.create_team("demo")
    await dispatch(cmd, target=persisted)
    assert not m.info
