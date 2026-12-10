import pytest

from treejcode.tools import ToolContext, ToolRegistry, setup_default_tools


def test_prompt_uses_explicit_environment_and_stable_prefix(tmp_path):
    from treejcode.core.prompt import build_system_prompt

    environment = {"cwd": tmp_path, "os_name": "TestOS", "plan_file": "design.md"}
    normal = build_system_prompt("  Custom role  ", mode="default", **environment)
    assert normal == (
        f"Custom role\n\nEnvironment:\n- Working directory: {tmp_path}\n- Operating system: TestOS"
    )
    plan = build_system_prompt("Custom role", mode="plan", **environment)
    assert plan.startswith(normal + "\n\n")
    assert all(x in plan for x in ("Plan Mode", "ReadFile", "Glob", "Grep", "design.md", "shell"))
    assert build_system_prompt(" ", mode="default", **environment).startswith(
        "You are treeJcode, a helpful AI coding assistant."
    )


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
