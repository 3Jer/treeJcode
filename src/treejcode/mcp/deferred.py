"""Session-local schema visibility, tool discovery, and prompt reminders."""

import json
from collections.abc import Iterator, Sequence
from typing import Any, Literal

from treejcode.config import MCPSettings
from treejcode.core.prompt.reminders import PromptContext, ReminderItem
from treejcode.mcp.wrapper import MCPToolWrapper
from treejcode.tools.base import BaseTool, Tool, ToolContext, ToolResult
from treejcode.tools.registry import ToolRegistry

type LoadingMode = Literal["eager", "client_deferred"]


def estimate_schema_tokens(schemas: Sequence[dict[str, Any]]) -> int:
    return max(1, len(json.dumps(list(schemas), ensure_ascii=False)) // 4) if schemas else 0


class DeferredToolController:
    def __init__(self, settings: MCPSettings) -> None:
        self._budget = int(settings.context_window_tokens * settings.defer_threshold_ratio)
        self._mode: LoadingMode | None = None
        self._mcp_tools: dict[str, MCPToolWrapper] = {}
        self._activated: set[str] = set()

    @property
    def mode(self) -> LoadingMode:
        return self._mode or "eager"

    def configure(self, mcp_tools: Sequence[MCPToolWrapper]) -> None:
        if self._mode is not None:
            return
        self._mcp_tools = {tool.name: tool for tool in mcp_tools}
        tokens = estimate_schema_tokens([tool.to_schema() for tool in mcp_tools])
        self._mode = "client_deferred" if tokens > self._budget else "eager"

    def _visible_tools(self, registry: ToolRegistry) -> Iterator[Tool]:
        return (
            tool
            for tool in registry.list_tools(enabled_only=True)
            if self.mode == "eager"
            or not isinstance(tool, MCPToolWrapper)
            or tool.name in self._activated
        )

    def visible_tool_schemas(self, registry: ToolRegistry) -> list[dict[str, Any]]:
        return [tool.to_schema() for tool in self._visible_tools(registry)]

    def visible_tool_names(self, registry: ToolRegistry) -> tuple[str, ...]:
        return tuple(tool.name for tool in self._visible_tools(registry))

    def search(self, query: str, *, limit: int = 10) -> list[MCPToolWrapper]:
        if self.mode != "client_deferred" or limit <= 0:
            return []
        query = query.strip()
        if query.startswith("select:"):
            names = dict.fromkeys(name.strip() for name in query.removeprefix("select:").split(","))
            tools = [self._mcp_tools[name] for name in names if name in self._mcp_tools]
        else:
            terms = set(query.lower().split())
            ranked = sorted((-_score(tool, terms), tool.name) for tool in self._mcp_tools.values())
            tools = [self._mcp_tools[name] for score, name in ranked if score < 0]
        matches = tools[:limit]
        self._activated.update(tool.name for tool in matches)
        return matches

    def unactivated_tools(self) -> tuple[MCPToolWrapper, ...]:
        if self.mode != "client_deferred":
            return ()
        return tuple(tool for name, tool in self._mcp_tools.items() if name not in self._activated)

    def reset_activated(self) -> None:
        self._activated.clear()


def _score(tool: MCPToolWrapper, terms: set[str]) -> int:
    properties = tool.input_schema.get("properties")
    fields = (
        tool.name,
        tool.server_name,
        tool.mcp_tool_name,
        tool.description,
        *(properties if isinstance(properties, dict) else ()),
    )
    return sum(term in field.lower() for field in fields for term in terms)


class ToolSearchTool(BaseTool):
    def __init__(self, controller: DeferredToolController) -> None:
        self._controller = controller
        super().__init__(
            name="ToolSearch",
            description="Find deferred MCP tools and load their parameter schemas.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": (
                            "Keywords to search deferred MCP tools, "
                            "or 'select:<tool_name>' for exact selection."
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 20,
                        "description": "Maximum number of matching tools to return (default 10).",
                    },
                },
                "required": ["query"],
            },
            category="read",
            execute_fn=self._search,
        )

    async def _search(self, params: dict[str, Any], ctx: ToolContext) -> ToolResult:
        query = params["query"]
        matches = self._controller.search(query, limit=params.get("limit", 10))
        if not matches:
            return ToolResult(content=f"No matching deferred MCP tools found for query: {query}")
        return ToolResult(
            content="\n\n".join(
                f"{tool.name} (server: {tool.server_name})\n{tool.description}\n"
                + json.dumps(tool.input_schema, ensure_ascii=False)
                for tool in matches
            )
        )


class DeferredToolsReminderProvider:
    def __init__(self, controller: DeferredToolController) -> None:
        self._controller = controller

    def get_reminders(self, context: PromptContext) -> tuple[ReminderItem, ...]:
        tools = self._controller.unactivated_tools()
        if not tools:
            return ()
        entries = "\n".join(
            f"- {tool.name}: {' '.join(tool.description.split())[:80]}" for tool in tools
        )
        return (
            ReminderItem(
                content=(
                    "Call ToolSearch to load full parameter schemas "
                    "before invoking these MCP tools.\n" + entries
                ),
                placement="suffix",
                source="mcp_deferred_tools",
            ),
        )
