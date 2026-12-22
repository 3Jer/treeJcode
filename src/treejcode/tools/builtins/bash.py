"""Run an asynchronous shell command in the workspace."""

import asyncio
import codecs
import os
import signal
from contextlib import suppress
from pathlib import Path
from typing import Any

from treejcode.tools.base import BaseTool, CommandWrapper, PreparedCommand, ToolContext, ToolResult

_OUTPUT_LIMIT = 500_000
_TRUNCATION_NOTICE = "[Output truncated. Showing the tail.]\n"
_PIPE_DRAIN_SECONDS = 0.25

type _Capture = tuple[tuple[str, bool], tuple[str, bool], int]


class BashTool(BaseTool):
    """A shell tool that honors the command wrapper supplied by its caller."""


def create_bash(
    default_timeout_ms: int = 120_000, *, command_wrapper: CommandWrapper | None = None
) -> BashTool:
    async def execute(params: dict[str, Any], ctx: ToolContext) -> ToolResult:
        command = params["command"]
        wrapper = ctx.command_wrapper if ctx.command_wrapper is not None else command_wrapper
        try:
            prepared = (
                await wrapper.prepare(command, ctx.cwd)
                if wrapper is not None
                else PreparedCommand(shell_command=command)
            )
        except (OSError, RuntimeError) as exc:
            return ToolResult(content=str(exc), is_error=True)
        return await _run(prepared, ctx.cwd, params.get("timeout_ms", default_timeout_ms))

    return BashTool(
        name="Bash",
        description=(
            "Run a shell command in a fresh isolated subprocess rooted at the workspace directory. "
            "Reserve Bash for builds, tests, git, and system commands. Use dedicated file tools "
            "for reads, edits, and searches instead of cat, sed, find, and grep. "
            "Shell state such as cd does not persist between calls. "
            "Standard output and error are captured; long output "
            "is truncated to the last 500,000 characters, and a timeout kills the process group. "
            "Supply command as a shell string and timeout_ms in milliseconds (100 to 600,000, "
            f"default {default_timeout_ms})."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Command string passed to the shell."},
                "description": {
                    "type": "string",
                    "description": "Optional short description of what the command does.",
                },
                "timeout_ms": {
                    "type": "integer",
                    "default": default_timeout_ms,
                    "minimum": 100,
                    "maximum": 600_000,
                    "description": "Timeout in milliseconds.",
                },
            },
            "required": ["command"],
            "additionalProperties": False,
        },
        category="command",
        execute_fn=execute,
    )


async def _spawn(prepared: PreparedCommand, cwd: Path) -> asyncio.subprocess.Process:
    cwd = prepared.cwd if prepared.cwd is not None else cwd
    try:
        if prepared.argv is not None:
            return await asyncio.create_subprocess_exec(
                *prepared.argv,
                cwd=cwd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
                pass_fds=prepared.pass_fds,
            )
        assert prepared.shell_command is not None
        return await asyncio.create_subprocess_shell(
            prepared.shell_command,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    finally:
        if prepared.cleanup is not None:
            prepared.cleanup()


async def _run(prepared: PreparedCommand, cwd: Path, timeout_ms: int) -> ToolResult:
    spawn = asyncio.create_task(_spawn(prepared, cwd))
    try:
        process = await asyncio.shield(spawn)
    except asyncio.CancelledError:
        # A process can start before asyncio finishes connecting its pipes.
        with suppress(OSError):
            process = await spawn
            await _stop(process, asyncio.create_task(_collect(process)))
        raise

    completion = asyncio.create_task(_collect(process))
    timed_out = False
    try:
        stdout, stderr, exit_code = await asyncio.wait_for(
            asyncio.shield(completion), timeout_ms / 1000
        )
    except TimeoutError:
        timed_out = True
        stdout, stderr, exit_code = await _stop(process, completion)
    except asyncio.CancelledError:
        await _stop(process, completion)
        raise

    stdout_text, stdout_truncated = stdout
    stderr_text, stderr_truncated = stderr
    output = "\n".join(part for part in (stdout_text.rstrip(), stderr_text.rstrip()) if part)
    timeout_notice = f"Command timed out after {timeout_ms} ms." if timed_out else ""
    available = _OUTPUT_LIMIT - (len(timeout_notice) + 1 if timeout_notice else 0)
    truncated = stdout_truncated or stderr_truncated or len(output) > available
    if truncated:
        output = _TRUNCATION_NOTICE + output[-(available - len(_TRUNCATION_NOTICE)) :]
    if timeout_notice:
        output = "\n".join(part for part in (timeout_notice, output) if part)
    if not output:
        output = f"Command exited with code {exit_code}" if exit_code else "(no output)"

    return ToolResult(
        content=output,
        is_error=timed_out or exit_code != 0,
        metadata={"exit_code": exit_code, "timed_out": timed_out, "truncated": truncated},
    )


async def _collect(process: asyncio.subprocess.Process) -> _Capture:
    assert process.stdout is not None and process.stderr is not None
    stdout, stderr, exit_code = await asyncio.gather(
        _read_tail(process.stdout), _read_tail(process.stderr), process.wait()
    )
    return stdout, stderr, exit_code


async def _stop(
    process: asyncio.subprocess.Process, completion: asyncio.Task[_Capture]
) -> _Capture:
    _kill_group(process)
    try:
        return await asyncio.wait_for(asyncio.shield(completion), _PIPE_DRAIN_SECONDS)
    except TimeoutError:
        pass
    finally:
        if not completion.done():
            # A process that left the group can still hold the write ends of these pipes.
            # The Process API does not expose a public method to close its pipe transports.
            for fd in (1, 2):
                pipe = process._transport.get_pipe_transport(fd)
                if pipe is not None:
                    pipe.close()
    return await asyncio.shield(completion)


async def _read_tail(stream: asyncio.StreamReader) -> tuple[str, bool]:
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    tail = ""
    truncated = False
    while chunk := await stream.read(8192):
        tail += decoder.decode(chunk)
        if len(tail) > _OUTPUT_LIMIT:
            truncated = True
            tail = tail[-_OUTPUT_LIMIT:]
    tail += decoder.decode(b"", final=True)
    return tail[-_OUTPUT_LIMIT:], truncated or len(tail) > _OUTPUT_LIMIT


def _kill_group(process: asyncio.subprocess.Process) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except OSError:
        with suppress(ProcessLookupError):
            process.kill()
