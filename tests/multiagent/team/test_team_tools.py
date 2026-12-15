from treejcode.tools import ToolContext, ToolRegistry


async def test_tools(team, tmp_path):
    from treejcode.multiagent.team.tools import team_tools

    m, r = team
    tools = team_tools(m, "lead")
    assert {t.name for t in tools} == {
        "TeamCreate",
        "TeamDelete",
        "TeamSpawn",
        "TeamStop",
        "TeamWait",
        "TaskCreate",
        "TaskUpdate",
        "TaskList",
        "SendMessage",
    }
    for t in tools:
        assert t.category == "read" and t.is_concurrency_safe == (t.name == "TaskList")
        assert t.input_schema["additionalProperties"] is False
    await m.spawn("alice", "go")
    registry = ToolRegistry()
    for tool in r.children["alice"].spec.extra_tools:
        registry.register(tool)
    assert {t.name for t in registry.list_tools()} == {
        "TaskCreate",
        "TaskUpdate",
        "TaskList",
        "SendMessage",
    }

    async def invoke(tool, **params):
        return await registry.execute(tool, params, ToolContext(tmp_path))

    assert (await invoke("TaskCreate", title="x", blocked_by=[{}])).is_error
    assert "T1" in (await invoke("TaskCreate", title="x", description="details")).content
    assert "ready" in (await invoke("TaskList")).content
    assert "details" in (await invoke("TaskList", task_id="T1")).content
    assert (await invoke("TaskUpdate", task_id="T1", claim=True, caller="bob")).is_error
    assert not (await invoke("TaskUpdate", task_id="T1", claim=True)).is_error
    assert m.board.get_task("T1").owner == "alice"
    assert (await invoke("SendMessage", to="*", message="no")).is_error
    assert not (await invoke("SendMessage", to="lead", message="yes")).is_error
    assert (await m.wait()).messages[0].sender == "alice"
    assert "T1" in await m.stop("alice")
    assert m.board.get_task("T1").status == "pending"


async def test_no_assignment_to_retiring_teammate(team, tmp_path, monkeypatch):
    import asyncio

    m, r = team
    await m.spawn("a", "go")
    await m.spawn("b", "go")
    await m.board.create_task(title="job")
    await m.board.update_task("T1", caller="a", claim=True)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def cleanup(name, wt):
        entered.set()
        await release.wait()
        return ""

    monkeypatch.setattr(m, "_cleanup", cleanup)
    stop = asyncio.create_task(m.stop("a"))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        update = next(t for t in r.children["b"].spec.extra_tools if t.name == "TaskUpdate")
        result = await update.execute(
            dict(task_id="T1", status="in_progress", owner="a"), ToolContext(tmp_path)
        )
    finally:
        release.set()
        await stop
    assert result.is_error and m.board.get_task("T1").owner is None
