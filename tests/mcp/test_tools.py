from pathlib import Path

from treejcode.tools import ToolContext, ToolRegistry, setup_default_tools


class EchoClient:
    async def call_tool(self, name, arguments):
        from treejcode.mcp.models import MCPCallResult, MCPRPCError

        if name == "fail":
            raise MCPRPCError(-32001, "remote failure")
        if name == "empty":
            return MCPCallResult(is_error=True)
        return MCPCallResult(
            content=[
                {"type": "text", "text": f"{name}: {arguments['id']}"},
                {"type": "image", "mimeType": "image/png", "data": "AAAA"},
                {"type": "resource", "resource": {"text": "embedded"}},
                {"type": "resource", "resource": {"uri": "memory:item"}},
                {"type": "future", "value": "中文"},
            ]
        )


def wrapped(name, *, description="", schema=None, server="notes"):
    from treejcode.mcp.models import MCPToolDefinition
    from treejcode.mcp.wrapper import MCPToolWrapper

    return MCPToolWrapper(
        server,
        MCPToolDefinition(name=name, description=description, input_schema=schema or {}),
        EchoClient(),
    )


def test_tool_names_are_sanitized_and_long_names_have_stable_digest():
    from treejcode.mcp.wrapper import build_mcp_tool_name

    assert build_mcp_tool_name("my.db", "查询/ok-1") == "mcp__my_db_____ok-1"
    assert build_mcp_tool_name("my_db", "query") != build_mcp_tool_name("my", "db_query")
    assert build_mcp_tool_name("x" * 60, "tool") == "mcp__" + "x" * 50 + "_43adda75"
    assert build_mcp_tool_name("x" * 60, "tool") != build_mcp_tool_name("x" * 61, "tool")


async def test_adapter_preserves_schema_and_translates_results():
    tool = wrapped(
        "read",
        description=" ",
        schema={
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
            "additionalProperties": False,
        },
    )
    assert tool.category == "command" and not tool.is_concurrency_safe
    assert tool.description == "MCP tool 'read' from server 'notes'"
    schema = tool.to_schema()["input_schema"]
    schema["properties"]["id"]["type"] = "integer"
    assert tool.to_schema()["input_schema"] == {
        "type": "object",
        "properties": {"id": {"type": "string"}},
        "required": ["id"],
        "additionalProperties": False,
    }
    result = await tool.execute({"id": "doc"}, ToolContext(Path("/")))
    assert result.content == (
        "read: doc\n[image: image/png, 4 chars base64]\nembedded\n"
        '[resource: memory:item]\n{"type": "future", "value": "中文"}'
    )
    assert not result.is_error and result.metadata == {"mcp_server": "notes", "mcp_tool": "read"}


async def test_adapter_normalizes_remote_and_empty_errors():
    for name, expected in [
        ("fail", "remote failure"),
        ("empty", "MCP tool returned an empty error."),
    ]:
        result = await wrapped(name).execute({}, ToolContext(Path("/")))
        assert result.is_error and expected in result.content
        assert result.metadata["mcp_tool"] == name


def test_threshold_includes_equality_and_mode_is_stable():
    from treejcode.config import MCPSettings
    from treejcode.mcp.deferred import DeferredToolController, estimate_schema_tokens

    assert estimate_schema_tokens([]) == 0
    assert estimate_schema_tokens([{"a": "中"}]) == 3
    tool = wrapped("a", description="x" * 318)
    assert estimate_schema_tokens([tool.to_schema()]) == 100
    controller = DeferredToolController(MCPSettings(context_window_tokens=1000))
    registry = ToolRegistry()
    registry.register(tool)
    controller.configure([tool])
    assert controller.mode == "eager"
    assert controller.visible_tool_names(registry) == ("mcp__notes__a",)
    controller.configure([wrapped("large", description="x" * 2000)])
    assert controller.mode == "eager"


async def test_deferred_search_ranking_activation_and_reminders(tmp_path):
    from treejcode.config import MCPSettings
    from treejcode.core.prompt import PromptContext
    from treejcode.mcp.deferred import (
        DeferredToolController,
        DeferredToolsReminderProvider,
        ToolSearchTool,
    )

    registry = setup_default_tools(ToolRegistry())
    a = wrapped("a", description="Lookup\n" + "x" * 400)
    b = wrapped("b", description="Lookup", schema={"properties": {"account": {"type": "string"}}})
    c = wrapped("c", description="Lookup")
    for tool in (c, b, a):
        registry.register(tool)
    controller = DeferredToolController(MCPSettings(context_window_tokens=1000))
    controller.configure([c, b, a])
    search = ToolSearchTool(controller)
    registry.register(search)
    assert search.category == "read" and search.is_concurrency_safe
    assert controller.mode == "client_deferred"
    names = controller.visible_tool_names(registry)
    assert "ReadFile" in names and "ToolSearch" in names and a.name not in names

    provider = DeferredToolsReminderProvider(controller)
    context = PromptContext(tmp_path, "default", "plan.md", 1)
    (reminder,) = provider.get_reminders(context)
    line = next(line for line in reminder.content.splitlines() if line.startswith(f"- {a.name}"))
    assert reminder.source == "mcp_deferred_tools" and reminder.placement == "suffix"
    assert len(line.split(": ", 1)[1]) <= 80 and "ToolSearch" in reminder.content

    ctx = ToolContext(tmp_path)
    lookup = await registry.execute("ToolSearch", {"query": "LOOKUP account", "limit": 1}, ctx)
    assert not lookup.is_error
    assert (
        b.name in lookup.content and '"account"' in lookup.content and a.name not in lookup.content
    )
    assert b.name in controller.visible_tool_names(registry)
    assert b.name not in provider.get_reminders(context)[0].content
    assert [tool.name for tool in controller.search("lookup", limit=3)] == [a.name, b.name, c.name]
    assert provider.get_reminders(context) == ()
    controller.reset_activated()
    assert [tool.name for tool in controller.search(f"select:{c.name}, {a.name}, {c.name}")] == [
        c.name,
        a.name,
    ]
    assert b.name not in controller.visible_tool_names(registry)
    assert (
        "No matching deferred MCP tools"
        in (await registry.execute("ToolSearch", {"query": "nonsense"}, ctx)).content
    )
    assert (await registry.execute("ToolSearch", {"query": "lookup", "limit": 21}, ctx)).is_error


async def test_mcp_schema_with_nullable_and_boolean_properties_validates_calls(tmp_path):
    registry = ToolRegistry()
    tool = wrapped(
        "read",
        schema={
            "properties": {
                "id": {"type": ["string", "null"]},
                "optional": True,
                "forbidden": False,
            },
            "required": ["id"],
        },
    )
    registry.register(tool)
    args = {"id": None, "optional": 5}
    assert registry.validate_call(tool.name, args) is None
    result = await registry.execute(tool.name, args, ToolContext(tmp_path))
    assert not result.is_error and result.content.splitlines()[0] == "read: None"
    assert registry.validate_call(tool.name, {"id": 5}).is_error
    assert registry.validate_call(tool.name, {"id": "read", "forbidden": True}).is_error
