import asyncio
import os
import sys

import pytest


@pytest.mark.asyncio
async def test_stdio_handles_large_messages_noise_and_stderr(tmp_path):
    from treejcode.mcp.transport import StdioTransport

    script = """
import json, sys
sys.stderr.write('x' * (160 * 1024) + '\\nready\\n')
sys.stderr.flush()
sys.stdout.buffer.write(b'\\xff\\nstartup banner\\n[]\\n  \\n')
request = json.loads(sys.stdin.readline())
print(json.dumps({'id': request['id'], 'value': 'λ' * 70000}), flush=True)
sys.stdin.read()
"""
    transport = StdioTransport(sys.executable, ("-u", "-c", script), cwd=tmp_path, env={})
    async with asyncio.timeout(5):
        await transport.start()
        try:
            await transport.send({"id": 7, "name": "测试"})
            assert await transport.receive() == {"id": 7, "value": "λ" * 70000}
        finally:
            await transport.aclose()
        assert "ready" in transport.stderr_tail
        assert len(transport.stderr_tail) <= 50
        await transport.aclose()


async def test_oversized_stdout_is_transport_error_and_child_is_reaped(tmp_path):
    from treejcode.mcp.models import MCPTransportError
    from treejcode.mcp.transport import StdioTransport

    script = """
import os, sys, time
print('{"pid": %d}' % os.getpid(), flush=True)
sys.stdout.write('a' * 400000)
sys.stdout.flush()
time.sleep(60)
"""
    transport = StdioTransport(
        sys.executable,
        ("-u", "-c", script),
        cwd=tmp_path,
        env={},
        max_message_bytes=1024,
        shutdown_timeout=0.05,
    )
    async with asyncio.timeout(5):
        await transport.start()
        try:
            pid = (await transport.receive())["pid"]
            with pytest.raises(MCPTransportError, match="1024"):
                await transport.receive()
        finally:
            await transport.aclose()

        if os.name == "posix":
            with pytest.raises(ChildProcessError):
                os.waitpid(pid, os.WNOHANG)
        with pytest.raises(MCPTransportError, match="closed"):
            await transport.send({"id": 9})


async def test_stdio_spawn_failure_can_be_closed(tmp_path):
    from treejcode.mcp.models import MCPTransportError
    from treejcode.mcp.transport import StdioTransport

    transport = StdioTransport(str(tmp_path / "missing"), cwd=tmp_path, env={})
    with pytest.raises(MCPTransportError, match="start"):
        await transport.start()
    await transport.aclose()
