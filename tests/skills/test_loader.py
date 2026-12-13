import pytest

from treejcode.skills import SkillError


async def test_priority(tmp_path, skill_file, manager):
    skill_file("foo", root=tmp_path / "builtin")
    skill_file("foo", root=tmp_path / "user/skills")
    skill_file("foo")
    skill_file("oops").write_text("invalid")
    path = skill_file("foo", file="foo/SKILL.md")
    for file in ["examples/a.md", "scripts/test", "__pycache__/x", ".git/x"]:
        resource = path.parent / file
        resource.parent.mkdir(exist_ok=True)
        resource.touch()
    result = await manager.initialize()
    assert len(result.warnings) == 2
    assert tuple(result.skills) == ("foo",)
    doc = await manager.load_document("foo")
    assert doc.metadata.overridden_from == ("user", "builtin")
    assert doc.metadata.source == "project" and doc.metadata.is_directory
    assert doc.resources == ("examples/a.md", "scripts/test")
    assert manager.read_only_roots() == (path.parent,)
    prompt = manager.format_skill_prompt(doc, " focus ")
    assert str(path.parent) in prompt and "examples/a.md" in prompt
    assert prompt.endswith("</skill>\n\n补充关注点：focus")


async def test_escape(tmp_path, skill_file, manager):
    outside = skill_file("outside", root=tmp_path)
    bad = skill_file("bad", file="bad/SKILL.md")
    bad.unlink()
    bad.symlink_to(outside)
    ok = skill_file("ok", file="ok/SKILL.md")
    (ok.parent / "escape").symlink_to(outside)
    await manager.initialize()
    assert len(manager.warnings()) == 1 and not manager.get_metadata("outside")
    assert not (await manager.load_document("ok")).resources
    ok.unlink()
    ok.symlink_to(outside)
    with pytest.raises(SkillError):
        await manager.load_document("ok")
