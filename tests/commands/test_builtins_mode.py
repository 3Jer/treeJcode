async def test_plan_toggle_and_enqueue(dispatch, agent, client, ui):
    await dispatch("/permission mode acceptEdits")
    assert agent.mode == "acceptEdits"
    assert agent.plan_file in await dispatch("/plan")
    assert agent.mode == "plan"
    assert "acceptEdits" in await dispatch("/p")
    await dispatch("/plan 设计缓存方案")
    await dispatch("/p 第二步")
    assert agent.mode == "plan"
    assert ui.prompts == [("设计缓存方案", None), ("第二步", None)]
    await dispatch("/plan")
    assert agent.mode == "acceptEdits"
    assert "未知命令: /do" in await dispatch("/do")
    assert not client.requests


async def test_permission_rules_and_mode(dispatch, agent, tmp_path, ui, client):
    assert "暂无自定义权限规则" in await dispatch("/permission")
    await dispatch("/permission mode bypassPermissions")
    assert agent.mode == "bypassPermissions" and ui.notices[-1][1] == "warning"
    assert "/permission [" in await dispatch("/perm mode wrong")
    assert "permissions.local.json" in await dispatch("/permission allow Bash(pytest *)")
    path = tmp_path / ".treejcode" / "permissions.local.json"
    before = path.read_text()
    assert "Bash(pytest *)" in before
    for sub in ("status", "list"):
        text = await dispatch(f"/perm {sub}")
        assert all(s in text for s in ("bypassPermissions", "off", "allow", "Bash(pytest *)"))
    assert "Invalid permission rule" in await dispatch("/permission allow Bash(")
    assert path.read_text() == before and not client.requests


async def test_sandbox_compatibility(dispatch, ui, monkeypatch, client):
    async def available(runner):
        return "/fake/bwrap", None

    async def unavailable(runner):
        return None, "offline probe"

    monkeypatch.setattr("treejcode.security.os_sandbox.probe_bwrap", available)
    assert (
        await dispatch("/sandbox")
        == await dispatch("/sandbox status")
        == (
            "Sandbox configured: off, effective: off, bwrap: unavailable, "
            "seccomp: inactive, network: allowed."
        )
    )
    for sub in ("auto", "on", "off"):
        assert await dispatch(f"/sandbox {sub}") == f"Sandbox: {sub.title()}."
    assert await dispatch("/sandbox unknown") == "/sandbox [auto|on|off|status]"
    monkeypatch.setattr("treejcode.security.os_sandbox.probe_bwrap", unavailable)
    assert "offline probe" in await dispatch("/sandbox on")
    assert ui.notices[-1][1] == "error" and ui.actions == ["refresh"] * 7
    assert not client.requests
