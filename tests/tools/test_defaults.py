import json

import pytest

from treejcode import tools


def test_default_tools_publish_schemas_and_execution_metadata():
    registry = tools.ToolRegistry()
    assert tools.setup_default_tools(registry) is registry
    expected_categories = {
        "ReadFile": "read",
        "WriteFile": "write",
        "EditFile": "write",
        "Bash": "command",
        "Glob": "read",
        "Grep": "read",
    }
    assert {tool.name: tool.category for tool in registry.list_tools()} == expected_categories
    for tool in registry.list_tools():
        assert tool.is_concurrency_safe == (tool.category == "read")
    for schema in registry.get_schemas():
        assert json.loads(json.dumps(schema)) == schema
        assert len(schema["description"]) > 120
        assert schema["input_schema"]["type"] == "object"
        assert (
            set(schema["input_schema"]["required"]) <= schema["input_schema"]["properties"].keys()
        )
    assert "ReadFile first" in registry.get("EditFile").description
    assert "does not persist" in registry.get("Bash").description


@pytest.mark.parametrize(
    ("name", "guidance"),
    [
        (
            "ReadFile",
            ("Bash", "cat", "head", "tail", "before editing with EditFile", "offset", "limit"),
        ),
        ("WriteFile", ("Bash", "redirection", "echo", "cat >", "EditFile")),
        ("EditFile", ("Bash", "sed", "awk", "ReadFile first")),
        ("Glob", ("Bash", "find", "ls", "path pattern")),
        ("Grep", ("Bash", "grep", "rg", "regular expression")),
        ("Bash", ("builds", "tests", "git", "system commands", "cat", "sed", "find", "grep")),
    ],
)
def test_default_tools_describe_when_to_prefer_dedicated_tools(name, guidance):
    registry = tools.setup_default_tools(tools.ToolRegistry())
    description = registry.get(name).description
    for phrase in guidance:
        assert phrase in description


async def test_default_setup_disables_writes_and_commands_and_configures_timeout(tmp_path):
    registry = tools.ToolRegistry()
    tools.setup_default_tools(registry, allow_write=False, allow_bash=False, bash_timeout_ms=555)
    assert {tool.name for tool in registry.list_tools()} == {"ReadFile", "Glob", "Grep"}
    assert {tool.name for tool in registry.list_tools(enabled_only=False)} == {
        "ReadFile",
        "WriteFile",
        "EditFile",
        "Glob",
        "Grep",
        "Bash",
    }
    ctx = tools.ToolContext(cwd=tmp_path)
    for name in ("WriteFile", "EditFile", "Bash"):
        assert (await registry.execute(name, {}, ctx)).is_error
    registry.enable("Bash")
    schema = registry.get("Bash").input_schema
    assert schema["properties"]["timeout_ms"] == {
        "type": "integer",
        "default": 555,
        "minimum": 100,
        "maximum": 600_000,
        "description": "Timeout in milliseconds.",
    }
