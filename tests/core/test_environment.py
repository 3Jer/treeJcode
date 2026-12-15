import asyncio
import os
from datetime import date

import pytest

_TODAY = date(2026, 12, 11)


@pytest.fixture
def isolated_git(monkeypatch):
    for key in tuple(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)


async def _git(cwd, *args):
    process = await asyncio.create_subprocess_exec(
        "git", *args, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    stdout, stderr = await process.communicate()
    assert process.returncode == 0, stderr.decode()
    return stdout.decode().strip()


def test_environment_render_includes_only_snapshot_fields(tmp_path):
    from treejcode.core.prompt import EnvironmentContext

    context = EnvironmentContext(tmp_path, "TestOS", _TODAY.isoformat(), True, "topic")
    assert context.render() == (
        f"## Environment\n- Working directory: {tmp_path}\n- Operating system: TestOS\n"
        "- Date: 2026-12-11\n- Git repository: yes (branch: topic)"
    )
    assert (
        EnvironmentContext(tmp_path, "TestOS", _TODAY.isoformat(), True)
        .render()
        .endswith("- Git repository: yes")
    )


@pytest.mark.usefixtures("isolated_git")
async def test_collect_environment_probes_explicit_directory(tmp_path, monkeypatch):
    from treejcode.core.prompt import EnvironmentContext, collect_environment

    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    assert await collect_environment(tmp_path, os_name="OfflineOS", today=_TODAY) == (
        EnvironmentContext(tmp_path, "OfflineOS", "2026-12-11")
    )

    await _git(repo, "init", "--initial-branch=topic")
    assert await collect_environment(repo, os_name="OfflineOS", today=_TODAY) == (
        EnvironmentContext(repo, "OfflineOS", "2026-12-11", True, "topic")
    )

    await _git(
        repo,
        "-c",
        "user.name=Offline",
        "-c",
        "user.email=offline@example.test",
        "commit",
        "--allow-empty",
        "-m",
        "Initial commit",
    )
    sha = await _git(repo, "rev-parse", "--short", "HEAD")
    await _git(repo, "checkout", "--detach")
    context = await collect_environment(repo, today=_TODAY)
    assert context.is_git_repo
    assert context.git_branch == f"detached@{sha}"
    assert context.date == "2026-12-11"


@pytest.mark.parametrize(("status", "stdout"), [(1, b"true\n"), (0, b"false\n"), (0, b"")])
async def test_git_probe_rejects_invalid_work_tree_result(tmp_path, monkeypatch, status, stdout):
    from treejcode.core.prompt import collect_environment

    class Probe:
        returncode = status

        async def communicate(self):
            return stdout, b""

    async def spawn(*args, **kwargs):
        assert args == ("git", "rev-parse", "--is-inside-work-tree")
        env = kwargs.pop("env")
        assert env["GIT_TERMINAL_PROMPT"] == "0" and env["GIT_ASKPASS"] == ""
        assert kwargs == {
            "stdin": asyncio.subprocess.DEVNULL,
            "cwd": tmp_path,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
        }
        return Probe()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    context = await collect_environment(tmp_path)
    assert not context.is_git_repo
    assert context.git_branch is None


async def test_missing_git_degrades_to_non_repo(tmp_path, monkeypatch):
    from treejcode.core.prompt import collect_environment

    async def spawn(*args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    context = await collect_environment(tmp_path)
    assert not context.is_git_repo
    assert context.git_branch is None


async def test_git_pipe_error_degrades_to_non_repo(tmp_path, monkeypatch):
    from treejcode.core.prompt import collect_environment

    operations = []

    class BrokenProbe:
        async def communicate(self):
            raise OSError("git stdout failed")

        def kill(self):
            operations.append("kill")

        async def wait(self):
            operations.append("wait")
            return -9

    async def spawn(*args, **kwargs):
        return BrokenProbe()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    context = await collect_environment(tmp_path)
    assert not context.is_git_repo
    assert context.git_branch is None
    assert operations == ["kill", "wait"]


@pytest.mark.parametrize("cancel", [False, True])
async def test_interrupted_git_probe_kills_and_waits(tmp_path, monkeypatch, cancel):
    from treejcode.core.prompt import collect_environment

    communicating = asyncio.Event()
    killed = asyncio.Event()
    operations = []

    class HangingProbe:
        returncode = None

        async def communicate(self):
            communicating.set()
            await killed.wait()
            return b"", b""

        def kill(self):
            operations.append("kill")
            killed.set()

        async def wait(self):
            assert killed.is_set()
            operations.append("wait")
            return -9

    async def spawn(*args, **kwargs):
        return HangingProbe()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    if cancel:
        task = asyncio.create_task(collect_environment(tmp_path))
        await asyncio.wait_for(communicating.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        context = await collect_environment(tmp_path, git_timeout_seconds=0.01)
        assert not context.is_git_repo
        assert context.git_branch is None
    assert operations == ["kill", "wait"]
