"""Workspace-scoped MCP startup, tool registration, and shutdown."""

import asyncio
import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from treejcode.config import MCPSettings
from treejcode.mcp.client import MCPClient
from treejcode.mcp.config import (
    MCPServerConfig,
    ResolvedMCPServerConfig,
    load_mcp_configs,
    resolve_server_config,
)
from treejcode.mcp.deferred import (
    DeferredToolController,
    DeferredToolsReminderProvider,
    ToolSearchTool,
)
from treejcode.mcp.models import MCPConfigError, MCPServerStatus
from treejcode.mcp.transport import MCPTransport, StdioTransport
from treejcode.mcp.wrapper import MCPToolWrapper
from treejcode.security.models import SecurityConfig
from treejcode.tools.registry import ToolRegistry

_LOG = logging.getLogger(__name__)


@dataclass(slots=True)
class _Discovery:
    status: MCPServerStatus
    tools: tuple[MCPToolWrapper, ...] = ()


class MCPManager:
    def __init__(
        self,
        cwd: Path,
        security_config: SecurityConfig,
        settings: MCPSettings | None = None,
        *,
        environ: Mapping[str, str] | None = None,
        transport_factory: Callable[[str, ResolvedMCPServerConfig], MCPTransport] | None = None,
    ) -> None:
        self._cwd = cwd
        self._security_config = security_config
        self._settings = settings.model_copy() if settings is not None else MCPSettings()
        self._environ = dict(os.environ if environ is None else environ)
        self._transport_factory = transport_factory or _stdio_transport
        self._clients: dict[str, MCPClient] = {}
        self._statuses: tuple[MCPServerStatus, ...] = ()
        self._initialized = False
        self._close_task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self.deferred = DeferredToolController(self._settings)
        self.reminder_provider = DeferredToolsReminderProvider(self.deferred)

    @property
    def statuses(self) -> tuple[MCPServerStatus, ...]:
        return self._statuses

    async def initialize(self, registry: ToolRegistry) -> tuple[MCPServerStatus, ...]:
        async with self._lock:
            if self._initialized or self._close_task is not None:
                return self._statuses
            return await self._initialize(registry)

    async def _initialize(self, registry: ToolRegistry) -> tuple[MCPServerStatus, ...]:
        try:
            entries, errors = await asyncio.to_thread(
                load_mcp_configs, self._cwd, self._security_config, self._settings
            )
        except (OSError, RuntimeError, ValueError) as exc:
            entries, errors = {}, (MCPConfigError(str(exc)),)
        statuses = [_failed("config.yaml", error) for error in errors]
        clients: dict[str, MCPClient] = {}
        try:
            discoveries = await asyncio.gather(
                *(self._discover(name, config, clients) for name, config in entries.items()),
                return_exceptions=True,
            )
            tools: list[MCPToolWrapper] = []
            for name, discovery in zip(entries, discoveries, strict=True):
                if isinstance(discovery, asyncio.CancelledError):
                    statuses.append(_failed(name, "MCP discovery was cancelled."))
                    continue
                if isinstance(discovery, BaseException):
                    statuses.append(_failed(name, discovery))
                    continue
                registered = [tool for tool in discovery.tools if _register(registry, tool)]
                statuses.append(discovery.status.model_copy(update={"tool_count": len(registered)}))
                tools.extend(registered)
            self.deferred.configure(tools)
            if self.deferred.mode == "client_deferred":
                _register(registry, ToolSearchTool(self.deferred))
        except (Exception, asyncio.CancelledError):
            await _close_clients(clients)
            raise

        self._clients = clients
        self._statuses = tuple(statuses)
        self._initialized = True
        return self._statuses

    async def _discover(
        self,
        name: str,
        config: MCPServerConfig | MCPConfigError,
        clients: dict[str, MCPClient],
    ) -> _Discovery:
        if isinstance(config, MCPConfigError):
            return _Discovery(_failed(name, config))
        if not config.enabled:
            return _Discovery(MCPServerStatus(name=name, state="disabled"))

        try:
            resolved = resolve_server_config(config, self._cwd, self._environ)
            client = MCPClient(
                self._transport_factory(name, resolved),
                connect_timeout=self._settings.connect_timeout_seconds,
                call_timeout=self._settings.call_timeout_seconds,
            )
            clients[name] = client
            async with asyncio.timeout(self._settings.connect_timeout_seconds):
                info = await client.connect()
                definitions = await client.list_tools()
            return _Discovery(
                MCPServerStatus(name=name, state="connected", server_info=info.server_info),
                tuple(MCPToolWrapper(name, definition, client) for definition in definitions),
            )
        except (Exception, asyncio.CancelledError) as exc:
            if client := clients.pop(name, None):
                await _close_clients({name: client})
            if isinstance(exc, asyncio.CancelledError):
                raise
            error = "MCP startup timed out." if isinstance(exc, TimeoutError) else str(exc)
            return _Discovery(_failed(name, error))

    def visible_tool_schemas(self, registry: ToolRegistry) -> list[dict[str, Any]]:
        return self.deferred.visible_tool_schemas(registry)

    def visible_tool_names(self, registry: ToolRegistry) -> tuple[str, ...]:
        return self.deferred.visible_tool_names(registry)

    async def aclose(self) -> None:
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._shutdown())
        try:
            await asyncio.shield(self._close_task)
        except asyncio.CancelledError:
            await asyncio.gather(self._close_task, return_exceptions=True)
            raise

    async def _shutdown(self) -> None:
        async with self._lock:
            await _close_clients(self._clients)
            self._clients.clear()
            self._statuses = tuple(
                status.model_copy(update={"state": "closed"}) for status in self._statuses
            )


def _stdio_transport(_name: str, config: ResolvedMCPServerConfig) -> MCPTransport:
    return StdioTransport(config.command, config.args, cwd=config.cwd, env=config.env)


def _failed(name: str, error: BaseException | str) -> MCPServerStatus:
    _LOG.warning("MCP server '%s' failed to connect: %s", name, error)
    return MCPServerStatus(name=name, state="failed", error=str(error))


def _register(registry: ToolRegistry, tool: MCPToolWrapper | ToolSearchTool) -> bool:
    try:
        registry.register(tool)
    except ValueError as exc:
        _LOG.warning("Skipping duplicate MCP tool: %s", exc)
        return False
    return True


async def _close_clients(clients: Mapping[str, MCPClient]) -> None:
    results = await asyncio.gather(
        *(client.aclose() for client in clients.values()), return_exceptions=True
    )
    for name, result in zip(clients, results, strict=True):
        if isinstance(result, BaseException):
            _LOG.warning("Could not close MCP server '%s': %s", name, result)
