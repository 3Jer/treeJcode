import asyncio
from contextlib import asynccontextmanager, suppress

import pytest


class FakeTransport:
    stderr_tail = ("diagnostic",)

    def __init__(self):
        self.inbound = asyncio.Queue()
        self.outbound = asyncio.Queue()
        self.closed = asyncio.Event()

    async def start(self):
        pass

    async def send(self, message):
        self.outbound.put_nowait(message)

    async def receive(self):
        return await self.inbound.get()

    async def aclose(self):
        self.closed.set()

    def reply(self, request, result):
        self.inbound.put_nowait({"jsonrpc": "2.0", "id": request["id"], "result": result})


@asynccontextmanager
async def connected_client(**kwargs):
    from treejcode.mcp.client import MCPClient

    transport = FakeTransport()
    client = MCPClient(transport, **kwargs)
    async with asyncio.timeout(5):
        connect = asyncio.create_task(client.connect())
        try:
            request = await transport.outbound.get()
            assert request == {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "treejcode", "version": "0.1.0"},
                },
            }
            transport.reply(
                request,
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}, "extension": True},
                    "serverInfo": {"name": "fixture"},
                },
            )
            info = await connect
            assert info.protocol_version == "2024-11-05"
            assert info.server_info.name == "fixture"
            assert await transport.outbound.get() == {
                "jsonrpc": "2.0",
                "method": "notifications/initialized",
            }
            yield client, transport
        finally:
            connect.cancel()
            await asyncio.gather(connect, return_exceptions=True)
            await client.aclose()
            assert transport.closed.is_set()


async def test_list_tools_follows_cursors():
    async with connected_client() as (client, transport):
        listing = asyncio.create_task(client.list_tools())
        request = await transport.outbound.get()
        assert (request["id"], request["method"], request["params"]) == (2, "tools/list", {})
        transport.reply(request, {"tools": [{"name": "lookup"}], "nextCursor": "next"})
        request = await transport.outbound.get()
        assert request["params"] == {"cursor": "next"}
        transport.reply(request, {"tools": [{"name": "read", "inputSchema": {"required": ["id"]}}]})
        tools = await listing
        assert [tool.name for tool in tools] == ["lookup", "read"]
        assert tools[1].input_schema == {"required": ["id"]}


@pytest.mark.parametrize("repeat", [True, False])
async def test_list_tools_rejects_repeated_cursor_or_more_than_100_pages(repeat):
    from treejcode.mcp.models import MCPProtocolError

    async with connected_client() as (client, transport):
        listing = asyncio.create_task(client.list_tools())
        for page in range(2 if repeat else 100):
            request = await transport.outbound.get()
            transport.reply(request, {"tools": [], "nextCursor": "repeat" if repeat else str(page)})
        with pytest.raises(MCPProtocolError, match="cursor" if repeat else "100"):
            await listing
        assert transport.outbound.empty()


async def test_multiplexes_out_of_order_responses_and_server_requests():
    async with connected_client() as (client, transport):
        first = asyncio.create_task(client.call_tool("first", {"a": 1}))
        second = asyncio.create_task(client.call_tool("second", {}))
        req1, req2 = await transport.outbound.get(), await transport.outbound.get()
        assert req1["params"] == {"name": "first", "arguments": {"a": 1}}
        assert (req1["id"], req2["id"], req2["method"]) == (2, 3, "tools/call")

        transport.inbound.put_nowait(
            {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}
        )
        transport.inbound.put_nowait({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        transport.inbound.put_nowait({"jsonrpc": "2.0", "id": "reverse", "method": "roots/list"})
        assert await transport.outbound.get() == {"jsonrpc": "2.0", "id": 2, "result": {}}
        error = await transport.outbound.get()
        assert error["id"] == "reverse" and error["error"]["code"] == -32601

        transport.reply(req2, {"content": [{"type": "text", "text": "second"}]})
        transport.reply(req1, {"content": [{"type": "text", "text": "first"}], "isError": True})
        assert (await second).content[0]["text"] == "second"
        result = await first
        assert result.content[0]["text"] == "first"
        assert result.is_error


async def test_cancelled_call_does_not_disconnect_and_eof_wakes_other_calls():
    from treejcode.mcp.models import MCPTransportError

    async with connected_client(call_timeout=60) as (client, transport):
        cancelled = asyncio.create_task(client.call_tool("cancelled", {}))
        cancel_request = await transport.outbound.get()
        cancelled.cancel()
        with suppress(asyncio.CancelledError):
            await cancelled
        transport.reply(cancel_request, {})
        survivor = asyncio.create_task(client.call_tool("survivor", {}))
        transport.reply(await transport.outbound.get(), {})
        result = await survivor
        assert result.content == [] and not result.is_error

        pending = [asyncio.create_task(client.call_tool("pending", {})) for _ in range(2)]
        for _ in pending:
            await transport.outbound.get()
        transport.inbound.put_nowait(None)
        results = await asyncio.gather(*pending, return_exceptions=True)
        assert all(isinstance(error, MCPTransportError) for error in results)
        assert all("diagnostic" in str(error) for error in results)
        with pytest.raises(MCPTransportError):
            await client.call_tool("disconnected", {})


async def test_call_reports_rpc_error_and_malformed_result():
    from treejcode.mcp.models import MCPProtocolError, MCPRPCError

    async with connected_client() as (client, transport):
        task = asyncio.create_task(client.call_tool("rpc_error", {}))
        request = await transport.outbound.get()
        transport.inbound.put_nowait(
            {
                "jsonrpc": "2.0",
                "id": request["id"],
                "error": {"code": -32000, "message": "failed", "data": {"extra": True}},
            }
        )
        with pytest.raises(MCPRPCError) as caught:
            await task
        assert (caught.value.code, caught.value.message, caught.value.data) == (
            -32000,
            "failed",
            {"extra": True},
        )
        task = asyncio.create_task(client.call_tool("invalid", {}))
        transport.reply(await transport.outbound.get(), {"content": "invalid"})
        with pytest.raises(MCPProtocolError, match="tools/call"):
            await task


async def test_initialize_failure_closes_transport():
    from treejcode.mcp.client import MCPClient
    from treejcode.mcp.models import MCPProtocolError

    transport = FakeTransport()
    client = MCPClient(transport)
    async with asyncio.timeout(5):
        task = asyncio.create_task(client.connect())
        transport.reply(await transport.outbound.get(), {"protocolVersion": "2025-03-26"})
        with pytest.raises(MCPProtocolError, match="initialize"):
            await task
    assert transport.closed.is_set()


@pytest.mark.parametrize("cancelled", [True, False])
async def test_connect_cancellation_or_timeout_closes_transport(cancelled):
    from treejcode.mcp.client import MCPClient
    from treejcode.mcp.models import MCPTimeoutError

    transport = FakeTransport()
    client = MCPClient(transport, connect_timeout=0.1)
    async with asyncio.timeout(5):
        task = asyncio.create_task(client.connect())
        await transport.outbound.get()
        if cancelled:
            task.cancel()
        with pytest.raises(asyncio.CancelledError if cancelled else MCPTimeoutError):
            await task
    assert transport.closed.is_set()


async def test_call_timeout_keeps_connection_open():
    from treejcode.mcp.models import MCPTimeoutError

    async with connected_client(call_timeout=0.1) as (client, transport):
        call = asyncio.create_task(client.call_tool("slow", {}))
        late = await transport.outbound.get()
        with pytest.raises(MCPTimeoutError, match="tools/call"):
            await call
        transport.reply(late, {})
        call = asyncio.create_task(client.call_tool("quick", {}))
        transport.reply(await transport.outbound.get(), {})
        assert (await call).content == []


async def test_eof_wakes_request_even_while_send_is_waiting_on_the_transport():
    from treejcode.mcp.models import MCPTransportError

    async with connected_client(call_timeout=60) as (client, transport):
        original_send = transport.send
        blocked = asyncio.Event()
        cancelled = asyncio.Event()

        async def blocked_send(message):
            await original_send(message)
            try:
                await blocked.wait()
            finally:
                cancelled.set()

        transport.send = blocked_send
        call = asyncio.create_task(client.call_tool("pending", {}))
        try:
            await transport.outbound.get()
            transport.inbound.put_nowait(None)
            with pytest.raises(MCPTransportError, match="EOF"):
                await asyncio.wait_for(call, 0.3)
            assert cancelled.is_set()
        finally:
            blocked.set()
            await asyncio.gather(call, return_exceptions=True)
