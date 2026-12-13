import asyncio

from treejcode.config import SkillConfig
from treejcode.core.prompt.reminders import PromptContext


async def test_catalog(manager, skill_file, tmp_path, security):
    from treejcode.skills.manager import SkillManager
    from treejcode.skills.provider import SkillReminderProvider

    for i in range(10):
        skill_file(f"a{i}", description="x" * 150)
    await asyncio.gather(manager.initialize(), manager.initialize())
    assert manager.generation == 1
    other = SkillManager(tmp_path / "else", security)
    await other.initialize()
    assert {s.name: s.mode for s in other.list_skills()} == {
        "commit": "inline",
        "review": "fork",
        "skill-creator": "inline",
    }
    provider = SkillReminderProvider(manager, SkillConfig(catalog_max_chars=500))
    ctx = PromptContext(tmp_path, "default", "plan.md", 1)
    (item,) = provider.get_reminders(ctx)
    assert (item.source, item.placement) == ("skills", "prefix")
    assert len(item.content) <= 500 and "/skills list" in item.content
    assert "private SOP" not in item.content and "a0:" in item.content
    skill_file("a0", description="changed")
    assert provider.get_reminders(ctx) == (item,)
    await manager.reload()
    assert "changed" in provider.get_reminders(ctx)[0].content
    disabled = SkillManager(tmp_path, security, SkillConfig(enabled=False))
    assert not (await disabled.initialize()).skills


async def test_resource_limit(tmp_path, security, skill_file):
    from treejcode.skills.manager import SkillManager

    path = skill_file("limited", file="limited/SKILL.md")
    for name in ("b", "a"):
        (path.parent / name).touch()
    manager = SkillManager(tmp_path, security, SkillConfig(max_resource_files=1))
    assert (await manager.load_document("limited")).resources == ("a",)


async def test_new_body_cannot_run_under_stale_execution_metadata(manager, skill_file):
    import pytest

    from treejcode.skills import SkillError

    skill_file("edit")
    await manager.initialize()
    skill_file("edit", options="mode: fork\nallowedTools: []", body="updated")
    with pytest.raises(SkillError, match="/skills reload"):
        await manager.load_document("edit")
    await manager.reload()
    doc = await manager.load_document("edit")
    assert (
        doc.body == "updated" and doc.metadata.mode == "fork" and doc.metadata.allowed_tools == ()
    )
