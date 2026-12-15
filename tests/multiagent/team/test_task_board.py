import asyncio
import json

import pytest

from treejcode.multiagent.team.models import TeamError


async def test_dag(tmp_path):
    from treejcode.multiagent.team.task_board import SharedTaskBoard

    path = tmp_path / "tasks.json"
    board = SharedTaskBoard(path, max_tasks=2)
    for kwargs in (
        {"title": " "},
        {"title": "x", "blocked_by": ["T1"]},
        {"title": "x", "owner": "bob", "valid_owners": frozenset({"lead"})},
    ):
        with pytest.raises(TeamError):
            await board.create_task(**kwargs)
    await board.create_task(title="first")
    second = await board.create_task(title="second", blocked_by=["T1", "T1"])
    assert second.blocked_by == ("T1",) and not board.is_ready(second)
    with pytest.raises(TeamError):
        await board.create_task(title="third")
    for dep in ("T1", "T2", "T3"):
        with pytest.raises(TeamError):
            await board.update_task("T1", caller="lead", add_blocked_by=[dep])
    for kwargs in (dict(claim=True), dict(status="in_progress")):
        with pytest.raises(TeamError, match="blocked"):
            await board.update_task("T2", caller="alice", **kwargs)
    await board.update_task("T1", caller="lead", status="completed", result_summary="done")
    assert board.counts() == (1, 2) and board.is_ready(second)
    results = await asyncio.gather(
        *(board.update_task("T2", caller=name, claim=True) for name in ("alice", "bob")),
        return_exceptions=True,
    )
    assert sum(isinstance(x, TeamError) for x in results) == 1
    winner = board.get_task("T2").owner
    assert winner in {"alice", "bob"}
    assert board.list_tasks(owner=winner, status="in_progress")[0].id == "T2"
    assert await board.release_owner_tasks(winner) == ("T2",)
    assert board.get_task("T2").owner is None
    data = json.loads(path.read_text())
    assert data[0]["result_summary"] == "done" and data[1]["status"] == "pending"


async def test_snapshot_failure(tmp_path):
    from treejcode.multiagent.team.task_board import SharedTaskBoard

    board = SharedTaskBoard(tmp_path)
    with pytest.raises(TeamError):
        await board.create_task(title="x")
    assert board.counts() == (0, 0)
