"""Adapt discovered MCP tools to the engine's tool contract."""

import hashlib
import json
import re
from copy import deepcopy
from typing import Any, Protocol

from treejcode.mcp.models import MCPCallResult, MCPError, MCPToolDefinition
from treejcode.tools.base import BaseTool, ToolContext, ToolResult

_UNSAFE_NAME_CHAR = re.compile(r"[^A-Za-z0-9_-]")


def build_mcp_tool_name(server_name: str, tool_name: str) -> str:
    server = _UNSAFE_NAME_CHAR.sub("_", server_name) or "_"
    tool = _UNSAFE_NAME_CHAR.sub("_", tool_name) or "_"
    candidate = f"mcp__{server}__{tool}"
    if len(candidate) <= 64:
        return candidate
    digest = hashlib.sha256(f"{server_name}\0{tool_name}".encode()).hexdigest()[:8]
    return f"{candidate[:55]}_{digest}"


class _ToolClient(Protocol):
    async def call_tool(self, name: str, arguments: dict[str, Any]) -> MCPCallResult: ...


class MCPToolWrapper(BaseTool):
    def __init__(self, server_name: str, tool_def: MCPToolDefinition, client: _ToolClient) -> None:
        self.server_name = server_name
        self.mcp_tool_name = tool_def.name
        self._client = client
        schema = deepcopy(tool_def.input_schema)
        schema["type"] = "object"
        super().__init__(
            name=build_mcp_tool_name(server_name, tool_def.name),
            description=tool_def.description.strip()
            or f"MCP tool '{tool_def.name}' from server '{server_name}'",
            input_schema=schema,
            category="command",
            execute_fn=self._call,
            is_concurrency_safe=False,
        )

    async def _call(self, params: dict[str, Any], ctx: ToolContext) -> ToolResult:
        metadata = {"mcp_server": self.server_name, "mcp_tool": self.mcp_tool_name}
        try:
            result = await self._client.call_tool(self.mcp_tool_name, params)
        except MCPError as exc:
            return ToolResult(
                content=f"MCP tool '{self.name}' failed: {exc}", is_error=True, metadata=metadata
            )

        chunks = [_render_item(item) for item in result.content]
        text = "\n".join(chunks)
        if result.is_error and not text.strip():
            text = "MCP tool returned an empty error."
        return ToolResult(content=text, is_error=result.is_error, metadata=metadata)


def _render_item(item: dict[str, Any]) -> str:
    match item.get("type"):
        case "text":
            text = item.get("text", "")
            if isinstance(text, str):
                return text
        case "image":
            data = item.get("data", "")
            if isinstance(data, str):
                return f"[image: {item.get('mimeType', 'unknown')}, {len(data)} chars base64]"
        case "resource":
            resource = item.get("resource")
            if isinstance(resource, dict):
                if isinstance(text := resource.get("text"), str):
                    return text
                return f"[resource: {resource.get('uri', 'unknown')}]"
    return json.dumps(item, ensure_ascii=False)
