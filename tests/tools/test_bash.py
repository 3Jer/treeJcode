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
    code = "print('head' + 'x' * 31_000 + 'tail')"
    result = await bash(f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}")
    assert not result.is_error
    assert len(result.content) <= 30_000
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
