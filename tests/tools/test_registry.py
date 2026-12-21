import asyncio

import pytest

from treejcode import tools


@pytest.fixture
def sample():
    async def execute(params, ctx):
        return tools.ToolResult(content=f"{params['name']} in {ctx.cwd.name}")

    return tools.BaseTool(
        name="sample",
        description="sample tool",
        category="read",
        execute_fn=execute,
        input_schema={
            "type": "object",
            "required": ["name"],
            "additionalProperties": False,
            "properties": {
                "name": {"type": "string"},
                "count": {"type": "integer", "minimum": 1, "maximum": 3},
                "size": {"type": "number", "minimum": 0, "maximum": 5},
                "action": {"enum": ["print", "echo"]},
                "flag": {"type": "boolean"},
                "items": {"type": "array"},
                "options": {"type": "object"},
            },
        },
    )


async def test_registry_registers_and_toggles_tools(sample, tmp_path):
    ctx = tools.ToolContext(cwd=tmp_path)
    registry = tools.ToolRegistry()
    registry.register(sample, enabled=False)
    registry.register(
        tools.BaseTool(
            "other",
            "other tool",
            {"type": "object"},
            "command",
            sample.execute,
            is_concurrency_safe=True,
        )
    )
    assert registry.get("sample") is sample
    assert registry.get("missing") is None
    assert not registry.is_enabled("missing")
    with pytest.raises(ValueError):
        registry.register(sample)
    with pytest.raises(KeyError):
        registry.enable("missing")
    with pytest.raises(KeyError):
        registry.disable("missing")
    assert [tool.name for tool in registry.list_tools()] == ["other"]
    assert [tool.name for tool in registry.list_tools(enabled_only=False)] == ["sample", "other"]
    assert [schema["name"] for schema in registry.get_schemas()] == ["other"]
    assert (await registry.execute("missing", {}, ctx)).content == "Unknown tool: missing"
    result = await registry.execute("sample", {}, ctx)
    assert result.is_error and result.content == "Tool 'sample' is currently disabled."
    registry.enable("sample")
    assert registry.is_enabled("sample")
    assert registry.get_schemas() == [
        {"name": "sample", "description": "sample tool", "input_schema": sample.input_schema},
        {"name": "other", "description": "other tool", "input_schema": {"type": "object"}},
    ]
    assert sample.is_concurrency_safe and registry.get("other").is_concurrency_safe
    assert (
        await registry.execute("sample", {"name": "ok"}, ctx)
    ).content == f"ok in {tmp_path.name}"
    registry.disable("sample")
    assert not registry.is_enabled("sample")


@pytest.mark.parametrize(
    ("params", "detail"),
    [
        ([], "object"),
        ({}, "name"),
        ({"name": 1}, "name"),
        ({"name": "x", "count": True}, "count"),
        ({"name": "x", "size": False}, "size"),
        ({"name": "x", "count": 0}, "count"),
        ({"name": "x", "count": 4}, "count"),
        ({"name": "x", "action": "bad"}, "action"),
        ({"name": "x", "flag": 1}, "flag"),
        ({"name": "x", "items": {}}, "items"),
        ({"name": "x", "options": []}, "options"),
        ({"name": "x", "surprise": 0}, "surprise"),
    ],
)
async def test_schema_validation_rejects_invalid_parameters(sample, tmp_path, params, detail):
    registry = tools.ToolRegistry()
    registry.register(sample)
    result = await registry.execute("sample", params, tools.ToolContext(cwd=tmp_path))
    assert result.is_error
    assert result.content.startswith("Invalid parameters for sample:")
    assert detail in result.content
    assert result.metadata == {"error_kind": "tool_arg_error"}


@pytest.mark.parametrize("detail", ["bad JSON", "", None, 42])
def test_raw_arguments_take_precedence_over_schema(sample, detail):
    registry = tools.ToolRegistry()
    registry.register(sample)
    result = registry.validate_call("sample", {"_raw": "{bad", "_parse_error": detail})
    assert result is not None and result.is_error
    message = "bad JSON" if detail == "bad JSON" else "Tool arguments must be a valid JSON object."
    assert result.content == f"Invalid parameters for sample: {message}"
    assert result.metadata == {"error_kind": "tool_arg_error"}


def test_tool_availability_errors_take_precedence_over_raw_arguments(sample):
    registry = tools.ToolRegistry()
    registry.register(sample, enabled=False)
    for name in ("missing", "sample"):
        result = registry.validate_call(name, {"_raw": "null"})
        assert result is not None and result.is_error
        assert "error_kind" not in result.metadata


async def test_middleware_wraps_fifo_and_can_short_circuit(sample, tmp_path):
    observed = []

    async def outer(tool, params, ctx, call_next):
        observed.append(("outer before", tool.name, ctx.cwd))
        result = await call_next(tool, {"name": params["name"].upper()}, ctx)
        observed.append("outer after")
        return result.model_copy(update={"content": f"[{result.content}]"})

    async def inner(tool, params, ctx, call_next):
        observed.append("inner before")
        if params["name"] == "STOP":
            return tools.ToolResult(content="short-circuit")
        result = await call_next(tool, params, ctx)
        observed.append("inner after")
        return result

    registry = tools.ToolRegistry()
    registry.register(sample)
    registry.add_middleware(outer)
    registry.add_middleware(inner)
    ctx = tools.ToolContext(cwd=tmp_path)
    assert (
        await registry.execute("sample", {"name": "ok"}, ctx)
    ).content == f"[OK in {tmp_path.name}]"
    assert observed == [
        ("outer before", "sample", tmp_path),
        "inner before",
        "inner after",
        "outer after",
    ]
    observed.clear()
    assert (await registry.execute("sample", {"name": "stop"}, ctx)).content == "[short-circuit]"
    assert observed == [("outer before", "sample", tmp_path), "inner before", "outer after"]


async def test_recoverable_exceptions_are_results_but_cancellation_propagates(tmp_path):

    async def failing(params, _ctx):
        if params.get("cancel"):
            raise asyncio.CancelledError
        raise OSError("fixture failure")

    registry = tools.ToolRegistry()
    registry.register(tools.BaseTool("broken", "fails", {}, "write", failing))
    ctx = tools.ToolContext(cwd=tmp_path)
    result = await registry.execute("broken", {}, ctx)
    assert result.is_error and result.content == "Tool 'broken' failed: fixture failure"
    with pytest.raises(asyncio.CancelledError):
        await registry.execute("broken", {"cancel": True}, ctx)
