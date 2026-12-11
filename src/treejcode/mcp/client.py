"""JSON-RPC request multiplexing and the MCP tools protocol."""

import asyncio
import logging
from typing import Any

from pydantic import BaseModel, ValidationError

from treejcode.mcp.models import (
    MCPCallResult,
    MCPInitializeResult,
    MCPProtocolError,
    MCPRPCError,
    MCPTimeoutError,
    MCPToolDefinition,
    MCPTransportError,
)
from treejcode.mcp.transport import MCPTransport

MCP_PROTOCOL_VERSION = "2025-03-26"
_MAX_TOOL_PAGES = 100
_LOG = logging.getLogger(__name__)


class MCPClient:
    def __init__(
        self,
        transport: MCPTransport,
        *,
        connect_timeout: float = 15.0,
        call_timeout: float = 60.0,
        client_name: str = "treejcode",
        client_version: str = "0.1.0",
    ) -> None:
        self._transport = transport
        self._connect_timeout = connect_timeout
        self._call_timeout = call_timeout
        self._client_info = {"name": client_name, "version": client_version}
        self._next_id = 1
        self._pending: dict[int | str, asyncio.Future[dict[str, Any]]] = {}
        self._reader: asyncio.Task[None] | None = None
        self._close_task: asyncio.Task[None] | None = None
        self._connect_lock = asyncio.Lock()
        self._initialized: MCPInitializeResult | None = None
        self._disconnect_reason: str | None = None

    async def connect(self) -> MCPInitializeResult:
        async with self._connect_lock:
            self._check_connection()
            if self._initialized is not None:
                return self._initialized
            try:
                async with asyncio.timeout(self._connect_timeout):
                    await self._transport.start()
                    self._check_connection()
                    self._reader = asyncio.create_task(self._read_loop())
                    result = await self._request(
                        "initialize",
                        {
                            "protocolVersion": MCP_PROTOCOL_VERSION,
                            "capabilities": {},
                            "clientInfo": self._client_info,
                        },
                        self._connect_timeout,
                    )
                    initialized = _parse_result(MCPInitializeResult, "initialize", result)
                    await self._transport.send(
                        {"jsonrpc": "2.0", "method": "notifications/initialized"}
                    )
                    self._check_connection()
                    self._initialized = initialized
                    return initialized
            except TimeoutError as exc:
                await self.aclose()
                raise MCPTimeoutError("MCP initialize timed out.") from exc
            except (Exception, asyncio.CancelledError):
                await self.aclose()
                raise

    async def list_tools(self) -> list[MCPToolDefinition]:
        self._check_initialized()
        tools: list[MCPToolDefinition] = []
        params: dict[str, Any] = {}
        seen_cursors: set[str] = set()
        for _ in range(_MAX_TOOL_PAGES):
            result = await self._request("tools/list", params, self._call_timeout)
            entries = result.get("tools", [])
            if not isinstance(entries, list):
                raise MCPProtocolError("Invalid MCP tools/list result: tools must be an array.")
            tools.extend(_parse_result(MCPToolDefinition, "tools/list", item) for item in entries)
            cursor = result.get("nextCursor")
            if cursor is None or cursor == "":
                return tools
            if not isinstance(cursor, str) or cursor in seen_cursors:
                raise MCPProtocolError("Invalid or repeated MCP tools/list cursor.")
            seen_cursors.add(cursor)
            params = {"cursor": cursor}
        raise MCPProtocolError(f"MCP tools/list exceeded {_MAX_TOOL_PAGES} pages.")

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> MCPCallResult:
        self._check_initialized()
        result = await self._request(
            "tools/call", {"name": name, "arguments": arguments}, self._call_timeout
        )
        return _parse_result(MCPCallResult, "tools/call", result)

    def _check_connection(self) -> None:
        if self._disconnect_reason is not None:
            raise MCPTransportError(self._disconnect_reason)

    def _check_initialized(self) -> None:
        self._check_connection()
        if self._initialized is None:
            raise MCPTransportError("MCP client is not initialized.")

    async def _request(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        self._check_connection()
        request_id = self._next_id
        self._next_id += 1
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        send = asyncio.create_task(
            self._transport.send(
                {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
            )
        )
        try:
            async with asyncio.timeout(timeout):
                # EOF can arrive while stdin is still backpressured.
                await asyncio.wait((send, future), return_when=asyncio.FIRST_COMPLETED)
                if future.done():
                    return future.result()
                await send
                return await future
        except TimeoutError as exc:
            raise MCPTimeoutError(f"MCP {method} timed out.") from exc
        finally:
            self._pending.pop(request_id, None)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                future.exception()
            if not send.done():
                send.cancel()
            await asyncio.gather(send, return_exceptions=True)

    async def _read_loop(self) -> None:
        reason = "MCP transport disconnected (EOF)."
        try:
            while (message := await self._transport.receive()) is not None:
                await self._dispatch(message)
        except Exception as exc:
            reason = f"MCP transport disconnected: {exc}"
        finally:
            self._disconnect(reason)

    async def _dispatch(self, message: dict[str, Any]) -> None:
        if message.get("jsonrpc") != "2.0":
            _LOG.debug("Ignoring message without JSON-RPC 2.0 version.")
            return
        method = message.get("method")
        if "id" not in message:
            _LOG.debug("Ignoring MCP server notification: %s", method)
            return
        request_id = message["id"]
        if type(request_id) not in (int, str):
            _LOG.debug("Ignoring message with invalid JSON-RPC ID.")
            return
        if "method" in message:
            reply: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id}
            if method == "ping":
                reply["result"] = {}
            else:
                reply["error"] = {"code": -32601, "message": f"Method not supported: {method}"}
            await self._transport.send(reply)
            return

        future = self._pending.pop(request_id, None)
        if future is None or future.done():
            _LOG.debug("Ignoring MCP response with unknown or finished ID: %s", request_id)
            return
        if "error" in message:
            error = message["error"]
            if (
                isinstance(error, dict)
                and type(error.get("code")) is int
                and isinstance(error.get("message"), str)
            ):
                future.set_exception(
                    MCPRPCError(error["code"], error["message"], error.get("data"))
                )
            else:
                future.set_exception(MCPProtocolError("Invalid MCP JSON-RPC error object."))
        elif isinstance(result := message.get("result"), dict):
            future.set_result(result)
        else:
            future.set_exception(MCPProtocolError("MCP JSON-RPC result must be an object."))

    def _disconnect(self, reason: str) -> None:
        if self._disconnect_reason is not None:
            return
        tail = self._transport.stderr_tail
        self._disconnect_reason = reason + ("\nMCP stderr:\n" + "\n".join(tail) if tail else "")
        for future in self._pending.values():
            if not future.done():
                future.set_exception(MCPTransportError(self._disconnect_reason))
        self._pending.clear()

    async def aclose(self) -> None:
        if self._close_task is None:
            self._disconnect("MCP client is closed.")
            self._close_task = asyncio.create_task(self._shutdown())
        try:
            await asyncio.shield(self._close_task)
        except asyncio.CancelledError:
            await asyncio.gather(self._close_task, return_exceptions=True)
            raise

    async def _shutdown(self) -> None:
        try:
            if self._reader is not None:
                self._reader.cancel()
                await asyncio.gather(self._reader, return_exceptions=True)
        finally:
            await self._transport.aclose()


def _parse_result[T: BaseModel](model: type[T], method: str, result: Any) -> T:
    try:
        return model.model_validate(result, strict=True)
    except ValidationError as exc:
        raise MCPProtocolError(f"Invalid MCP {method} result: {exc}") from exc
