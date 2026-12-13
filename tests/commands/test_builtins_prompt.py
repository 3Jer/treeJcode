import pytest


@pytest.mark.parametrize("focus", ["", "重点看并发"])
async def test_review_defers_prompt(dispatch, ui, client, agent, focus):
    command = f"/review {focus}".strip()
    await dispatch(command)
    assert ui.skills == [("review", focus, command)]
    doc = await agent.load_skill_document("review")
    assert doc.metadata.mode == "fork"
    prompt = agent.skill_manager.format_skill_prompt(doc, focus)
    assert all(s in prompt for s in ("git diff", "边界条件", "权限边界", "资源释放", "测试覆盖"))
    assert ("补充关注点：" in prompt) == bool(focus)
    if focus:
        assert prompt.endswith(focus)
    assert not client.requests
