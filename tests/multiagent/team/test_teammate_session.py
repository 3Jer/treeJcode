import asyncio

import pytest

from treejcode.multiagent.team.models import TeamError


async def test_boundary_limit_and_delta(team):
    m, r = team
    info = await m.spawn("alice", "first")
    child = r.children["alice"]
    assert await asyncio.wait_for(child.prompts.get(), 1) == "first"
    await m.send_message("lead", "alice", "next")
    child.finish.put_nowait("one")
    assert "next" in await asyncio.wait_for(child.prompts.get(), 1)
    assert info.wake_count == 1
    child.finish.put_nowait("two")
    result = await m.wait(target="alice", timeout_seconds=1)
    assert result.messages[0].kind == "idle_notice"
    assert info.total_iterations == 4 and info.last_summary == "two"
    assert len(r.usage) == 2 and r.usage[0] == r.usage[1]
    assert list(r.usage[1].model_dump().values()) == [2, 3, 4, 5]
    with pytest.raises(TeamError, match="wake"):
        await m.send_message("lead", "alice", "third")
    assert (await m.wait()).messages[0].kind == "error_notice"
    await m.stop("alice")
    assert child.closed and not m.members


async def test_failure_releases_claim(team):
    m, r = team
    await m.spawn("a", "go")
    await m.board.create_task(title="task")
    await m.board.update_task("T1", caller="a", claim=True)
    r.children["a"].finish.put_nowait(RuntimeError("oops"))
    result = await m.wait(timeout_seconds=1)
    assert "oops" in result.messages[0].content
    assert not m.members and m.board.get_task("T1").owner is None


async def test_drain_timeout_never_interrupts_cleanup(team):
    m, r = team
    await m.spawn("a", "go")
    child = r.children["a"]
    entered = asyncio.Event()
    release = asyncio.Event()

    async def close():
        entered.set()
        await release.wait()
        child.closed = True

    child.aclose = close
    child.finish.put_nowait(RuntimeError("failed"))
    await asyncio.wait_for(entered.wait(), 1)
    stop = asyncio.create_task(m.stop("a"))
    try:
        done, _ = await asyncio.wait([stop], timeout=0.15)
    finally:
        release.set()
    assert not done
    await stop
    assert child.closed and not m.members
