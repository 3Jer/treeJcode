from contextlib import aclosing

import pytest

from treejcode.commands import Command, CommandDispatcher, create_default_registry, parse_command
from treejcode.core import AgentLoop
from treejcode.llm.fake import FakeLLMClient
from treejcode.session.manager import ConversationManager
from treejcode.tools import ToolContext, ToolRegistry


async def test_reload(tmp_path, security, skill_file, ui):
    client = FakeLLMClient()
    registry = create_default_registry()
    tools = ToolRegistry()
    agent = AgentLoop(
        client, ConversationManager(), tools, ToolContext(tmp_path), security_config=security
    )

    async def dispatch(text):
        await CommandDispatcher(registry).dispatch(parse_command(text), agent=agent, ui=ui)
        return ui.notices[-1][0]

    for name in ("clear", "help", "h", "skills"):
        skill_file(name)
    skill_file("review", options="allowedTools: []")
    skill_file("bad").write_text("broken")
    skills = await agent.init_skills(registry)
    assert len(skills) == 7 and len(agent.skill_warnings()) == 5
    assert registry.find("h").name == "help"
    assert registry.find("clear").source == "builtin"
    result = await tools.execute("LoadSkill", {"name": "help"}, ToolContext(tmp_path))
    assert not result.is_error and "private SOP" in result.content
    result = await tools.execute("LoadSkill", {"name": "oops"}, ToolContext(tmp_path))
    assert result.is_error and "Available skills: " in result.content
    assert "/review [skill]" in await dispatch("/help")
    assert "Skills: 7" in await dispatch("/status")
    listing = await dispatch("/skills")
    assert listing == await dispatch("/skills list")
    assert "conflicts" in listing and "bad.md" in listing
    assert "review [inline] [project]" in listing and "builtin" in listing
    assert "private SOP" not in listing
    for command in ("/skills show", "/skills huh"):
        assert "/skills [list|show <name>|reload]" in await dispatch(command)
    await dispatch("/skills show missing")
    assert ui.notices[-1][1] == "warning"
    path = skill_file("new", file="new/SKILL.md", options="mode: fork\nmodel: small")
    (path.parent / "notes").touch()
    assert registry.find("new") is None
    assert "8" in await dispatch("/skills reload")
    detail = await dispatch("/skills show new")
    assert all(x in detail for x in ("small", "notes", "private SOP", str(path), "allowedTools"))
    await dispatch("/new first\nsecond")
    assert ui.skills == [("new", "first\nsecond", "/new first\nsecond")]
    skill_file("new", file="new/SKILL.md", description="updated")
    await dispatch("/skills reload")
    assert registry.find("new").description == "updated"
    path.unlink()
    await dispatch("/skills reload")
    assert not registry.find("new") and not client.requests
    async with aclosing(agent.run("busy")) as stream:
        await anext(stream)
        with pytest.raises(RuntimeError):
            await agent.reload_skills(registry)


def test_unregister_source():
    registry = create_default_registry()
    command = registry.register(
        Command(
            "project",
            "desc",
            "prompt",
            registry.find("help").handler,
            aliases=("custom",),
            source="skill",
        )
    )
    assert registry.unregister_by_source("skill") == (command,)
    assert not registry.find("custom") and registry.find("help")
