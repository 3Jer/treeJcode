"""Asynchronous newline-delimited JSON over MCP subprocess pipes."""

import asyncio
import json
import logging
from collections import deque
from collections.abc import Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any, Protocol

from treejcode.mcp.models import MCPTransportError

_LOG = logging.getLogger(__name__)
_STDERR_LINE_BYTES = 4096


class MCPTransport(Protocol):
    @property
    def stderr_tail(self) -> tuple[str, ...]: ...

    async def start(self) -> None: ...
    async def send(self, message: dict[str, Any]) -> None: ...
    async def receive(self) -> dict[str, Any] | None: ...
    async def aclose(self) -> None: ...


class StdioTransport:
    def __init__(
        self,
        command: str,
        args: Sequence[str] = (),
        *,
        cwd: Path,
        env: Mapping[str, str],
        max_message_bytes: int = 16 * 1024 * 1024,
        shutdown_timeout: float = 2.0,
    ) -> None:
        self._argv = (command, *args)
        self._cwd = cwd
        self._env = dict(env)
        self._max_message_bytes = max_message_bytes
        self._shutdown_timeout = shutdown_timeout
        self._process: asyncio.subprocess.Process | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._close_task: asyncio.Task[None] | None = None
        self._stderr_tail: deque[str] = deque(maxlen=50)
        self._start_lock = asyncio.Lock()
        self._read_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()

    @property
    def stderr_tail(self) -> tuple[str, ...]:
        return tuple(self._stderr_tail)

    async def start(self) -> None:
        try:
            async with self._start_lock:
                if self._close_task is not None:
                    raise MCPTransportError("MCP transport is closed.")
                if self._process is not None:
                    return
                # Keep ownership of the child even if cancellation arrives during spawn.
                spawn = asyncio.create_task(self._spawn())
                try:
                    await asyncio.shield(spawn)
                except asyncio.CancelledError:
                    await asyncio.gather(spawn, return_exceptions=True)
                    raise
        except asyncio.CancelledError:
            await self.aclose()
            raise

    async def _spawn(self) -> None:
        try:
            process = await asyncio.create_subprocess_exec(
                *self._argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self._cwd,
                env=self._env,
                limit=self._max_message_bytes,
            )
        except (OSError, ValueError) as exc:
            raise MCPTransportError(f"Could not start MCP subprocess: {exc}") from exc
        self._process = process
        assert process.stderr is not None
        self._stderr_task = asyncio.create_task(self._drain_stderr(process.stderr))

    async def send(self, message: dict[str, Any]) -> None:
        async with self._write_lock:
            process = self._process
            if (
                self._close_task is not None
                or process is None
                or process.returncode is not None
                or process.stdin is None
                or process.stdin.is_closing()
            ):
                raise MCPTransportError("MCP subprocess stdin is closed.")
            try:
                line = json.dumps(
                    message, separators=(",", ":"), ensure_ascii=False, allow_nan=False
                )
                process.stdin.write((line + "\n").encode("utf-8"))
                await process.stdin.drain()
            except (OSError, ValueError, TypeError, RecursionError) as exc:
                raise MCPTransportError(f"Could not send MCP message: {exc}") from exc

    async def receive(self) -> dict[str, Any] | None:
        async with self._read_lock:
            process = self._process
            if self._close_task is not None or process is None or process.stdout is None:
                raise MCPTransportError("MCP subprocess stdout is closed.")
            while True:
                try:
                    line = await process.stdout.readline()
                except ValueError as exc:
                    raise self._oversized_message() from exc
                except OSError as exc:
                    raise MCPTransportError(f"Could not read MCP stdout: {exc}") from exc
                if not line:
                    return None
                if len(line.removesuffix(b"\n")) > self._max_message_bytes:
                    raise self._oversized_message()
                if not line.strip():
                    continue
                try:
                    message = json.loads(line.decode("utf-8"))
                    if isinstance(message, dict):
                        return message
                except (UnicodeError, ValueError, RecursionError):
                    pass
                _LOG.warning("Ignoring a non-JSON-object line on MCP stdout.")

    def _oversized_message(self) -> MCPTransportError:
        return MCPTransportError(f"MCP stdout line exceeds {self._max_message_bytes} bytes.")

    async def _drain_stderr(self, stream: asyncio.StreamReader) -> None:
        partial = b""
        while chunk := await stream.read(_STDERR_LINE_BYTES):
            *lines, partial = (partial + chunk).split(b"\n")
            for line in lines:
                self._record_stderr(line)
            partial = partial[-_STDERR_LINE_BYTES:]
        if partial:
            self._record_stderr(partial)

    def _record_stderr(self, line: bytes) -> None:
        text = line[-_STDERR_LINE_BYTES:].decode("utf-8", errors="replace").rstrip("\r")
        self._stderr_tail.append(text)
        _LOG.debug("MCP stderr: %s", text)

    async def aclose(self) -> None:
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._shutdown())
        try:
            await asyncio.shield(self._close_task)
        except asyncio.CancelledError:
            await asyncio.gather(self._close_task, return_exceptions=True)
            raise

    async def _shutdown(self) -> None:
        async with self._start_lock:
            process = self._process
            if process is None:
                return
            assert process.stdin is not None and process.stdout is not None
            drain_stdout = asyncio.create_task(self._discard_stdout(process.stdout))
            try:
                process.stdin.close()
                with suppress(OSError, TimeoutError):
                    await asyncio.wait_for(process.stdin.wait_closed(), self._shutdown_timeout)
                if not await self._wait_for_exit(process):
                    with suppress(ProcessLookupError):
                        process.terminate()
                    if not await self._wait_for_exit(process):
                        with suppress(ProcessLookupError):
                            process.kill()
                        await process.wait()
            finally:
                assert self._stderr_task is not None
                for task in (drain_stdout, self._stderr_task):
                    task.cancel()
                await asyncio.gather(drain_stdout, self._stderr_task, return_exceptions=True)

    async def _discard_stdout(self, stream: asyncio.StreamReader) -> None:
        # Process.wait() can stall on a full pipe after the client reader exits.
        async with self._read_lock:
            while await stream.read(65536):
                pass

    async def _wait_for_exit(self, process: asyncio.subprocess.Process) -> bool:
        try:
            await asyncio.wait_for(process.wait(), self._shutdown_timeout)
        except TimeoutError:
            return False
        return True
