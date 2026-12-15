"""Collect stable work directory and Git metadata for a session."""

import asyncio
import platform
from contextlib import suppress
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from treejcode.worktree.git_ops import git_environment


@dataclass(frozen=True)
class EnvironmentContext:
    cwd: Path
    os_name: str
    date: str
    is_git_repo: bool = False
    git_branch: str | None = None

    def render(self) -> str:
        git_line = "yes" if self.is_git_repo else "no"
        if self.is_git_repo and self.git_branch:
            git_line = f"yes (branch: {self.git_branch})"
        return "\n".join(
            [
                "## Environment",
                f"- Working directory: {self.cwd}",
                f"- Operating system: {self.os_name}",
                f"- Date: {self.date}",
                f"- Git repository: {git_line}",
            ]
        )


async def _git(cwd: Path, timeout: float, *args: str) -> str | None:
    try:
        process = await asyncio.create_subprocess_exec(
            "git",
            *args,
            cwd=cwd,
            env=git_environment(),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError:
        return None

    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except (OSError, asyncio.CancelledError) as exc:
        with suppress(ProcessLookupError):
            process.kill()
        await process.wait()
        if isinstance(exc, asyncio.CancelledError):
            raise
        return None

    if process.returncode == 0:
        return stdout.decode(errors="replace").strip() or None
    return None


async def collect_environment(
    cwd: Path,
    *,
    os_name: str | None = None,
    today: date | None = None,
    git_timeout_seconds: float = 1.5,
) -> EnvironmentContext:
    snapshot_date = (today or date.today()).isoformat()
    system = platform.system() if os_name is None else os_name
    inside = await _git(cwd, git_timeout_seconds, "rev-parse", "--is-inside-work-tree")
    if inside != "true":
        return EnvironmentContext(cwd, system, snapshot_date)

    branch = await _git(cwd, git_timeout_seconds, "symbolic-ref", "--short", "HEAD")
    if branch is None:
        sha = await _git(cwd, git_timeout_seconds, "rev-parse", "--short", "HEAD")
        if sha is not None:
            branch = f"detached@{sha}"
    return EnvironmentContext(cwd, system, snapshot_date, is_git_repo=True, git_branch=branch)
