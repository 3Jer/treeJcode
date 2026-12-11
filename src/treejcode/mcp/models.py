"""MCP protocol data, server statuses, and errors."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class MCPError(Exception):
    """Base error for MCP operations."""


class MCPConfigError(MCPError):
    """Invalid MCP configuration."""


class MCPTransportError(MCPError):
    """MCP transport could not deliver messages."""


class MCPProtocolError(MCPError):
    """Invalid MCP response."""


class MCPTimeoutError(MCPError):
    """An MCP operation exceeded its deadline."""


class MCPRPCError(MCPError):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(f"JSON-RPC error {code}: {message}")
        self.code = code
        self.message = message
        self.data = data


class MCPServerInfo(BaseModel):
    name: str
    version: str = ""


class MCPServerCapabilities(BaseModel):
    model_config = ConfigDict(extra="allow")

    tools: dict[str, Any] | None = None
    resources: dict[str, Any] | None = None
    prompts: dict[str, Any] | None = None


class MCPInitializeResult(BaseModel):
    protocol_version: str = Field(validation_alias="protocolVersion")
    capabilities: MCPServerCapabilities
    server_info: MCPServerInfo | None = Field(default=None, validation_alias="serverInfo")

    model_config = ConfigDict(populate_by_name=True)


class MCPToolDefinition(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(min_length=1)
    description: str = ""
    input_schema: dict[str, Any] = Field(
        default_factory=lambda: {"type": "object", "properties": {}},
        validation_alias="inputSchema",
    )


class MCPCallResult(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    content: list[dict[str, Any]] = Field(default_factory=list)
    is_error: bool = Field(default=False, validation_alias="isError", strict=True)


class MCPServerStatus(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    state: Literal["connected", "failed", "disabled", "closed"]
    tool_count: int = 0
    error: str | None = None
    server_info: MCPServerInfo | None = None
