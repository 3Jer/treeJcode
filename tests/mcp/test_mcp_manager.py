import asyncio

from treejcode.config import MCPSettings
from treejcode.security.models import SecurityConfig
from treejcode.tools import ToolRegistry


class DiscoveryTransport:
    stderr_tail = ()

    def __init__(self, tools=(), *, gate=None, stall=False):
        self.tools = tools
        self.gate = gate
        self.stall = stall
        self.inbound = asyncio.Queue()
        self.started = asyncio.Event()
        self.listed = asyncio.Event()
        self.closed = asyncio.Event()

    async def start(self):
        self.started.set()
        if self.gate is not None:
            await self.gate.wait()

    async def send(self, message):
        method = message["method"]
        if method == "initialize" and not self.stall:
            self.inbound.put_nowait(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "result": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "test fixture"},
                    },
                }
            )
        if method == "tools/list":
            self.inbound.put_nowait(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "result": {"tools": list(self.tools)},
                }
            )
            self.listed.set()

    async def receive(self):
        return await self.inbound.get()

    async def aclose(self):
        self.closed.set()


def _mcp_config(tmp_path, text):
    config_dir = tmp_path / ".treejcode"
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text(text, encoding="utf-8")
    return SecurityConfig(global_config_dir=tmp_path / "global")


async def test_manager_discovers_concurrently_and_isolates_failed_servers(tmp_path):
    from treejcode.mcp.manager import MCPManager

    config = _mcp_config(
        tmp_path,
        """
mcp_servers:
  my.db: {command: python, args: ["${FILE}"]}
  my-db: {command: python}
  my_db: {command: python}
  stalled: {command: python}
  missing: {command: python, env: {TOKEN: "${MISSING}"}}
  remote: {url: "https://test.invalid"}
  disabled: {command: python, enabled: false}
""",
    )
    gate = asyncio.Event()
    servers = {
        "my.db": DiscoveryTransport([{"name": "read"}], gate=gate),
        "my-db": DiscoveryTransport([{"name": "read"}]),
        "my_db": DiscoveryTransport([{"name": "read"}, {"name": "unique"}]),
        "stalled": DiscoveryTransport(stall=True),
    }
    factories = []

    def factory(name, resolved):
        factories.append(name)
        assert "OPENAI_API_KEY" not in resolved.env
        if name == "my.db":
            assert resolved.args == ("fixture",)
        return servers[name]

    manager = MCPManager(
        tmp_path,
        config,
        MCPSettings(connect_timeout_seconds=0.5),
        environ={"FILE": "fixture", "OPENAI_API_KEY": "private"},
        transport_factory=factory,
    )
    registry = ToolRegistry()
    async with asyncio.timeout(5):
        first = asyncio.create_task(manager.initialize(registry))
        second = asyncio.create_task(manager.initialize(registry))
        try:
            await servers["my.db"].started.wait()
            await servers["my_db"].listed.wait()
            gate.set()
            statuses = {status.name: status for status in await first}
            assert await second == tuple(statuses.values())
            assert statuses["my.db"].state == "connected" and statuses["my.db"].tool_count == 1
            assert statuses["my_db"].tool_count == 1
            assert registry.get("mcp__my_db__read").server_name == "my.db"
            assert set(manager.visible_tool_names(registry)) == {
                "mcp__my_db__read",
                "mcp__my_db__unique",
                "mcp__my-db__read",
            }
            assert "timed out" in statuses["stalled"].error
            assert "MISSING" in statuses["missing"].error
            assert "Streamable HTTP" in statuses["remote"].error
            assert statuses["disabled"].state == "disabled"
            assert servers["stalled"].closed.is_set()
            assert len(factories) == 4
        finally:
            await manager.aclose()
            await asyncio.gather(first, second, return_exceptions=True)

        assert all(transport.closed.is_set() for transport in servers.values())
        assert all(status.state == "closed" for status in await manager.initialize(registry))


async def test_cancelled_discovery_closes_clients_and_can_retry(tmp_path):
    from treejcode.mcp.manager import MCPManager

    config = _mcp_config(
        tmp_path, "mcp_servers: {fast: {command: python}, slow: {command: python}}"
    )
    slow = DiscoveryTransport(stall=True)
    fast = DiscoveryTransport([{"name": "read"}])
    retry_count = {"fast": 0, "slow": 0}

    def factory(name, config):
        retry_count[name] += 1
        if retry_count[name] == 1:
            return fast if name == "fast" else slow
        return DiscoveryTransport([{"name": "read"}])

    manager = MCPManager(tmp_path, config, environ={}, transport_factory=factory)
    registry = ToolRegistry()
    async with asyncio.timeout(5):
        init = asyncio.create_task(manager.initialize(registry))
        try:
            await fast.listed.wait()
            await slow.started.wait()
            init.cancel()
            (result,) = await asyncio.gather(init, return_exceptions=True)
            assert isinstance(result, asyncio.CancelledError)
            assert fast.closed.is_set() and slow.closed.is_set()
            assert not registry.list_tools()
            assert [status.state for status in await manager.initialize(registry)] == [
                "connected",
                "connected",
            ]
        finally:
            await manager.aclose()


async def test_discovery_cancelled_by_one_transport_keeps_healthy_servers(tmp_path):
    from treejcode.mcp.manager import MCPManager

    class CancelledTransport(DiscoveryTransport):
        async def send(self, message):
            if message["method"] == "tools/list":
                raise asyncio.CancelledError
            await super().send(message)

    config = _mcp_config(tmp_path, "mcp_servers: {healthy: {command: x}, cancelled: {command: x}}")
    cancelled = CancelledTransport()
    healthy = DiscoveryTransport([{"name": "read"}])
    manager = MCPManager(
        tmp_path,
        config,
        environ={},
        transport_factory=lambda name, _: healthy if name == "healthy" else cancelled,
    )
    registry = ToolRegistry()
    async with asyncio.timeout(5):
        try:
            statuses = await manager.initialize(registry)
            assert [(status.name, status.state) for status in statuses] == [
                ("healthy", "connected"),
                ("cancelled", "failed"),
            ]
            assert cancelled.closed.is_set() and not healthy.closed.is_set()
            assert manager.visible_tool_names(registry) == ("mcp__healthy__read",)
        finally:
            await manager.aclose()
