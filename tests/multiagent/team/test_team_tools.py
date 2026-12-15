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
