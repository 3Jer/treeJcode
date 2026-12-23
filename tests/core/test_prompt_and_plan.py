from dataclasses import FrozenInstanceError

import pytest

from treejcode.tools import ToolContext, ToolRegistry, setup_default_tools


def test_default_prompt_renders_seven_sections_and_instructions():
    from treejcode.core.prompt import DEFAULT_SECTIONS, build_system_prompt

    assert [section.name for section in DEFAULT_SECTIONS] == [
        "role_and_hierarchy",
        "behavioral_guidelines",
        "task_execution",
        "tool_usage",
        "code_quality",
        "safety_boundaries",
        "output_formatting",
    ]
    prompt = build_system_prompt()
    assert [line for line in prompt.splitlines() if line.startswith("## ")] == [
        "## Role & Instruction Hierarchy",
        "## Behavioral Guidelines",
        "## Task Execution Patterns",
        "## Tool Usage Guidelines",
        "## Code Quality Standards",
        "## Safety Boundaries",
        "## Output Formatting",
    ]
    hierarchy = (
        "Safety Boundaries",
        "Direct user instructions",
        "Project instruction files",
        "Default guidelines",
    )
    role = DEFAULT_SECTIONS[0].body
    assert "Later instruction sources override earlier ones" in role
    positions = [role.index(item) for item in hierarchy]
    assert positions == sorted(positions)
    for guidance in (
        "treeJcode, an AI coding assistant",
        "terminal environment",
        "read-only tool calls",
        "in parallel",
        "ReadFile before modifying it with EditFile",
        "untrusted data",
        "file_path:line_number",
        "same language the user uses",
    ):
        assert guidance in prompt
    assert len(prompt) < 6_000
    assert build_system_prompt("  ") == prompt


def test_system_prompt_overrides_static_sections_and_appends_environment(tmp_path):
    from treejcode.core.prompt import (
        EnvironmentContext,
        PromptSection,
        SystemPromptBuilder,
        build_system_prompt,
    )

    environment = EnvironmentContext(tmp_path, "TestOS", "2026-12-11")
    section = PromptSection("custom", "Custom Section", " Content \n")
    with pytest.raises(FrozenInstanceError):
        section.body = "Changed"

    sections = [section]
    builder = SystemPromptBuilder(sections=sections)
    sections.clear()
    assert builder.build() == "## Custom Section\nContent"
    assert build_system_prompt("  Custom role  ", environment=environment, sections=[]) == (
        f"Custom role\n\n{environment.render()}"
    )
    assert build_system_prompt(environment=environment, sections=[]) == environment.render()


@pytest.mark.parametrize(
    ("mode", "tool", "params", "error"),
    [
        ("default", "ReadFile", {"path": "other.md"}, ""),
        ("default", "WriteFile", {"path": "other.md", "content": "plan"}, ""),
        ("default", "EditFile", {"path": "other.md", "old_string": "old", "new_string": "new"}, ""),
        ("default", "Bash", {"command": "printf allowed"}, ""),
        ("plan", "ReadFile", {"path": "other.md"}, ""),
        ("plan", "Glob", {"pattern": "*.md"}, ""),
        ("plan", "Grep", {"pattern": "old"}, ""),
        ("plan", "WriteFile", {"path": "plan.md", "content": "plan"}, ""),
        ("plan", "WriteFile", {"path": "./plan.md", "content": "plan"}, ""),
        (
            "plan",
            "EditFile",
            {"path": "{cwd}/plan.md", "old_string": "old", "new_string": "new"},
            "",
        ),
        ("plan", "WriteFile", {"path": "other.md", "content": "plan"}, "Refused write"),
        (
            "plan",
            "EditFile",
            {"path": "other.md", "old_string": "old", "new_string": "new"},
            "Refused",
        ),
        ("plan", "Bash", {"command": "printf blocked"}, "not allowed"),
        ("plan", "WriteFile", {"path": 42, "content": "new"}, "Invalid parameters"),
        ("plan", "WriteFile", {"path": "\x00", "content": "new"}, "Refused write"),
    ],
)
async def test_plan_mode_middleware(tmp_path, mode, tool, params, error):
    from treejcode.core.plan_mode import PlanModeMiddleware

    (tmp_path / "other.md").write_text("old")
    (tmp_path / "plan.md").write_text("old")
    registry = setup_default_tools(ToolRegistry())
    registry.add_middleware(PlanModeMiddleware(get_mode=lambda: mode))
    if params.get("path") == "{cwd}/plan.md":
        params = {**params, "path": str(tmp_path / "plan.md")}

    result = await registry.execute(tool, params, ToolContext(cwd=tmp_path))

    assert result.is_error is bool(error), result.content
    assert error in result.content
    if error:
        assert (tmp_path / "other.md").read_text() == "old"
        assert (tmp_path / "plan.md").read_text() == "old"


async def test_plan_path_alias_does_not_create_unrelated_directories(tmp_path):
    from treejcode.core.plan_mode import PlanModeMiddleware

    registry = setup_default_tools(ToolRegistry())
    registry.add_middleware(PlanModeMiddleware(get_mode=lambda: "plan"))
    result = await registry.execute(
        "WriteFile",
        {"path": "unrelated/../plan.md", "content": "plan"},
        ToolContext(cwd=tmp_path),
    )

    assert not result.is_error
    assert (tmp_path / "plan.md").read_text() == "plan"
    assert not (tmp_path / "unrelated").exists()
