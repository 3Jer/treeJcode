import asyncio
import fcntl
import shlex
import sys

import pytest

from treejcode.tools import ToolContext, ToolRegistry, builtins


@pytest.fixture
def bash(tmp_path):
    async def run(command, **params):
        registry = ToolRegistry()
        registry.register(builtins.create_bash())
        return await registry.execute(
            "Bash", {"command": command, **params}, ToolContext(cwd=tmp_path)
        )

    return run


@pytest.fixture
def background_child(tmp_path):
    script = tmp_path / "child.py"
    script.write_text(
        "import fcntl\n"
        "import time\n"
        "from pathlib import Path\n"
        "with open('child.lock', 'w') as lock:\n"
        "    fcntl.flock(lock, fcntl.LOCK_EX)\n"
        "    Path('ready').touch()\n"
        "    print('started child', flush=True)\n"
        "    time.sleep(30)\n",
        encoding="utf-8",
    )
    return f"{shlex.quote(sys.executable)} child.py & wait"


def _assert_child_released_lock(tmp_path):
    with (tmp_path / "child.lock").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


async def test_bash_starts_in_workspace_on_each_call_and_combines_output(tmp_path, bash):
    (tmp_path / "sub").mkdir()
    result = await bash("cd sub && pwd && printf 'stderr here' >&2")
    assert result.content.splitlines() == [str(tmp_path / "sub"), "stderr here"]
    assert result.metadata == {"exit_code": 0, "timed_out": False, "truncated": False}
    assert not result.is_error
    assert (await bash("pwd")).content == str(tmp_path)


async def test_bash_empty_output_reports_exit_status(bash):
    result = await bash("exit 7")
    assert result.is_error and result.content == "Command exited with code 7"
    assert result.metadata == {"exit_code": 7, "timed_out": False, "truncated": False}
    result = await bash("true")
    assert not result.is_error and result.content == "(no output)"


async def test_bash_timeout_kills_entire_process_group_with_partial_output(
    tmp_path, bash, background_child
):
    async with asyncio.timeout(4):
        result = await bash(background_child, timeout_ms=1_000)
    assert result.is_error
    assert "1000" in result.content and "started child" in result.content
    assert result.metadata["timed_out"] is True
    assert result.metadata["exit_code"] != 0
    _assert_child_released_lock(tmp_path)


async def test_bash_cancellation_kills_entire_process_group(tmp_path, bash, background_child):
    task = asyncio.create_task(bash(background_child))
    try:
        async with asyncio.timeout(4):
            while not (tmp_path / "ready").exists():
                if task.done():
                    pytest.fail(f"Bash exited before the child was ready: {await task}")
                await asyncio.sleep(0.01)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    _assert_child_released_lock(tmp_path)


async def test_bash_truncates_large_output(bash):
    code = "print('head' + 'x' * 501_000 + 'tail')"
    result = await bash(f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}")
    assert not result.is_error
    assert len(result.content) <= 500_000
    assert "truncated" in result.content.lower() and result.content.endswith("tail")
    assert result.metadata["truncated"] is True


async def test_bash_timeout_returns_when_detached_child_inherits_output(tmp_path, bash):
    script = tmp_path / "detached.py"
    script.write_text(
        "import os\n"
        "import time\n"
        "from pathlib import Path\n"
        "os.setsid()\n"
        "print('detached child started', flush=True)\n"
        "deadline = time.monotonic() + 5\n"
        "while not Path('stop').exists() and time.monotonic() < deadline:\n"
        "    time.sleep(0.01)\n",
        encoding="utf-8",
    )
    try:
        async with asyncio.timeout(3):
            result = await bash(
                f"{shlex.quote(sys.executable)} detached.py & wait", timeout_ms=1000
            )
        assert result.is_error and result.metadata["timed_out"]
        assert "detached child started" in result.content
    finally:
        (tmp_path / "stop").touch()


@pytest.mark.parametrize("outcome", ["success", "error", "cancel"])
async def test_bash_command_wrapper_releases_fd_on_spawn(tmp_path, monkeypatch, outcome):
    import os

    from treejcode.tools.base import PreparedCommand

    read_fd, write_fd = os.pipe()
    os.close(write_fd)
    started = asyncio.Event()
    release = asyncio.Event()
    cleanup_calls = []

    def cleanup():
        cleanup_calls.append(read_fd)
        os.close(read_fd)

    class Wrapper:
        async def prepare(self, command, cwd):
            assert (command, cwd) == ("true", tmp_path)
            return PreparedCommand(
                argv=("/bin/sh", "-c", command), cwd=cwd, pass_fds=(read_fd,), cleanup=cleanup
            )

    spawn = asyncio.create_subprocess_exec

    async def create(*argv, **kwargs):
        assert kwargs["pass_fds"] == (read_fd,)
        os.fstat(read_fd)
        started.set()
        if outcome == "cancel":
            await release.wait()
        if outcome in ("error", "cancel"):
            raise OSError("simulated spawn failure")
        return await spawn(*argv, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    try:
        registry = ToolRegistry()
        registry.register(builtins.create_bash(command_wrapper=Wrapper()))
        run = asyncio.create_task(
            registry.execute("Bash", {"command": "true"}, ToolContext(tmp_path))
        )
        if outcome == "cancel":
            await asyncio.wait_for(started.wait(), 2)
            run.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await run
        else:
            result = await asyncio.wait_for(run, 2)
            assert result.is_error is (outcome == "error")
        assert cleanup_calls == [read_fd]
        with pytest.raises(OSError):
            os.fstat(read_fd)
    finally:
        if not cleanup_calls:
            os.close(read_fd)


async def test_wrapper_failure_is_a_tool_error(tmp_path):
    class FailedWrapper:
        async def prepare(self, command, cwd):
            raise RuntimeError("Linux sandbox unavailable")

    result = await builtins.create_bash(command_wrapper=FailedWrapper()).execute(
        {"command": "true"}, ToolContext(tmp_path)
    )
    assert result.is_error and result.content == "Linux sandbox unavailable"


async def test_bash_preserves_large_log(bash):
    code = "print('head'+'x'*31000)"
    result = await bash(f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}")
    assert result.content.startswith("head") and not result.metadata["truncated"]


async def test_bash_accepts_optional_description(bash):
    result = await bash("echo ok", description="Verify echo output")
    assert not result.is_error and result.content == "ok"

    bad_type = await bash("echo ok", description=123)
    assert bad_type.is_error and bad_type.metadata.get("error_kind") == "tool_arg_error"

    unknown = await bash("echo ok", unknown_flag=True)
    assert unknown.is_error and unknown.metadata.get("error_kind") == "tool_arg_error"
