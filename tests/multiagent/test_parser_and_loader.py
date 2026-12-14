import pytest

from treejcode.config import SubAgentConfig
from treejcode.security.models import SecurityConfig


def doc(name="review", fields="", body="Inspect the code."):
    return f"---\nname: {name}\nwhenToUse: Look   around\n{fields}\n---\n{body}"


async def test_discovery(tmp_path):
    from treejcode.multiagent.loader import discover_agents

    project = tmp_path / ".treejcode" / "agents"
    user = tmp_path / "global" / "agents"
    security = SecurityConfig(global_config_dir=user.parent)
    for path in (project, user):
        path.mkdir(parents=True)
        (path / "a.md").write_text(
            doc("eXplore", "readOnly: true\nmax_turns: 3\ntools: [Glob]\ndisallowedTools: [Bash]")
        )
    (project / "b.md").write_text(doc("EXPLORE"))
    (project / "c.md").write_text(doc("unsafe", "permissionMode: bypassPermissions"))
    (project / "d.md").write_text(doc("future", "isolation: worktree"))
    (project / "e.md").write_text(doc("big", body="好" * 500))
    (project / "f.md").symlink_to(user / "a.md")
    (project / "g.md").write_bytes(b"a" * 1048577)
    (project / ".hidden.md").write_text(doc())
    result = await discover_agents(tmp_path, security, SubAgentConfig(max_body_bytes=1024))
    assert set(result.definitions) == {"explore", "plan", "general-purpose"}
    agent = result.definitions["explore"]
    assert (agent.name, agent.source, agent.overridden_from) == (
        "eXplore",
        "project",
        ("user", "builtin"),
    )
    assert agent.read_only and agent.max_turns == 3 and agent.tools == ("Glob",)
    assert agent.disallowed_tools == ("Bash",) and agent.description == "Look around"
    assert agent.system_prompt == "Inspect the code."
    assert len(result.warnings) == 6
    assert any("v14.0" in w.reason for w in result.warnings)
    assert any("bypassPermissions" in w.reason for w in result.warnings)
    result = await discover_agents(
        tmp_path,
        security,
        SubAgentConfig(allow_project_agents=False, enable_verification_agent=True),
    )
    assert result.definitions["explore"].source == "user" and not result.warnings
    assert result.definitions["verification"].background
    assert result.definitions["verification"].tools == ("ReadFile", "Grep", "Glob", "Bash")


@pytest.mark.parametrize(
    "fields",
    [
        "read_only: true\nreadOnly: false",
        "maxTurns: true",
        "description: twice",
        "tools: Bash",
        "permission_mode: other",
        "background: 1",
        "max_turns: 0",
        "disallowed_tools: [1]",
        "read_only: 'false'",
        "model: 7",
    ],
)
def test_invalid_fields(fields):
    from treejcode.multiagent.parser import SubAgentError, parse_agent

    with pytest.raises(SubAgentError):
        parse_agent(doc(fields=fields), source="user", config=SubAgentConfig())
