async def test_commands(dispatch, agent, tmp_path, client):
    listing = await dispatch("/agents")
    assert listing == await dispatch("/agents list")
    assert "Explore" in listing and "[read-only]" in listing and "fast" in listing
    assert "file_path:line_number" in await dispatch("/agents show explore")
    assert "未找到" in await dispatch("/agents show missing")
    directory = tmp_path / ".treejcode" / "agents"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "check.md").write_text("---\nname: Check\ndescription: test\n---\nhello")
    (directory / "bad.md").write_text("bad")
    text = await dispatch("/agents reload")
    assert "4" in text and "bad.md" in text
    assert "Check" in await dispatch("/agents")
    await dispatch("/permission mode dontAsk")
    assert agent.mode == "dontAsk" and agent.toggle_mode() == "default"
    assert not client.requests
    await agent.subagent_manager.invoke(
        dict(subagent_type="Check", prompt="go", description="audit")
    )
    text = await dispatch("/agents tasks")
    assert "sa_" in text and "failed" in text and "audit" in text
    await agent.aclose()
