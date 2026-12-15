"""Non-interactive Git operations and read-only linked checkout discovery."""

import asyncio
import os
import re
import signal
from contextlib import suppress
from pathlib import Path

from .models import RepoAnchor, WorktreeChangeStatus, WorktreeError


class BranchRemovalError(WorktreeError):
    """Git removed the checkout but could not remove its branch."""


class GitError(WorktreeError):
    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


def git_environment() -> dict[str, str]:
    env = os.environ.copy()
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_NAMESPACE"):
        env.pop(key, None)
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="", GCM_INTERACTIVE="never", LC_ALL="C")
    return env


async def _run_git(cwd: Path, *args: str, timeout: float) -> str:
    env = git_environment()
    spawn = asyncio.create_task(
        asyncio.create_subprocess_exec(
            "git",
            *args,
            cwd=cwd,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=os.name == "posix",
        )
    )
    try:
        proc = await asyncio.shield(spawn)
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError) as exc:
        with suppress(OSError):
            proc = await spawn
            with suppress(ProcessLookupError):
                if os.name == "posix":
                    os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
            await proc.communicate()
            await proc.wait()
        if isinstance(exc, asyncio.CancelledError):
            raise
        raise GitError(f"git {args[0]} timed out") from exc
    except OSError as exc:
        raise GitError(str(exc)) from exc
    if proc.returncode:
        raise GitError(
            err.decode(errors="replace").strip() or f"git {args[0]} failed", proc.returncode
        )
    return os.fsdecode(out).rstrip("\n")


async def resolve_repo_anchor(cwd: Path, *, timeout: float) -> RepoAnchor | None:
    try:
        result = await _run_git(
            cwd, "rev-parse", "--show-toplevel", "--git-common-dir", timeout=timeout
        )
    except GitError as exc:
        if "not a git repository" in str(exc):
            return None
        if "must be run in a work tree" in str(exc):
            raise WorktreeError("Bare Git repositories are not supported.") from exc
        raise
    lines = result.splitlines()
    if len(lines) != 2:
        raise WorktreeError("Invalid Git repository paths.")
    top, common = lines
    directory = await asyncio.to_thread((cwd / common).resolve)
    if directory.name != ".git":
        raise WorktreeError("Expected a primary repository with a .git directory.")
    return RepoAnchor(directory.parent, directory, Path(top))


async def resolve_head_info(cwd: Path, *, timeout: float) -> tuple[str, str]:
    try:
        sha = await _run_git(cwd, "rev-parse", "--verify", "HEAD", timeout=timeout)
    except GitError as exc:
        if exc.code != 128:
            raise
        raise WorktreeError(
            "Repository has no commits yet; create an initial commit before using worktrees."
        ) from exc
    branch = await _run_git(cwd, "rev-parse", "--abbrev-ref", "HEAD", timeout=timeout)
    return branch, sha


def git_directories(path: Path) -> tuple[Path, Path] | None:
    """Read a linked checkout pointer. Call from a worker thread."""
    marker = path / ".git"
    if marker.is_symlink() or not marker.is_file():
        return None
    prefix, sep, value = marker.read_text().strip().partition(": ")
    if not sep or prefix != "gitdir" or not value:
        return None
    directory = (path / value).resolve()
    if not directory.is_dir():
        return None
    pointer = directory / "commondir"
    common = (directory / pointer.read_text().strip()).resolve() if pointer.exists() else directory
    return (directory, common) if common.is_dir() else None


def read_head(path: Path, expected_common: Path | None = None) -> tuple[str | None, str] | None:
    try:
        dirs = git_directories(path)
        if dirs is None:
            return None
        directory, common = dirs
        if expected_common is not None:
            if common != expected_common or directory.parent != common / "worktrees":
                return None
            backlink = (directory / "gitdir").read_text().strip()
            if (directory / backlink).resolve() != path / ".git":
                return None
        sha = (directory / "HEAD").read_text().strip()
        branch = None
        if sha.startswith("ref: "):
            ref = sha[5:]
            if not ref.startswith("refs/") or ".." in ref:
                return None
            if ref.startswith("refs/heads/"):
                branch = ref.removeprefix("refs/heads/")
            for base in (common, directory):
                if (base / ref).is_file():
                    sha = (base / ref).read_text().strip()
                    break
            else:
                with (common / "packed-refs").open() as stream:
                    for line in stream:
                        if line.rstrip().endswith(" " + ref):
                            sha = line.split()[0]
                            break
        if re.fullmatch("[0-9a-fA-F]{40,64}", sha):
            return branch, sha
    except (OSError, ValueError, RuntimeError):
        return None
    return None


async def fast_resume_worktree(wt_path: Path) -> tuple[str | None, str] | None:
    return await asyncio.to_thread(read_head, wt_path)


async def create_git_worktree(
    repo_root: Path, wt_path: Path, branch: str, base_ref: str, *, timeout: float
) -> None:
    await asyncio.to_thread(wt_path.parent.mkdir, parents=True, exist_ok=True)
    await _run_git(
        repo_root, "worktree", "add", "-b", branch, "--", str(wt_path), base_ref, timeout=timeout
    )


async def inspect_worktree_changes(
    wt_path: Path,
    *,
    base_commit: str | None = None,
    branch: str | None = None,
    check_unmerged_globally: bool = False,
    timeout: float = 15.0,
) -> WorktreeChangeStatus:
    try:
        status = await _run_git(wt_path, "status", "--porcelain=v1", "-uall", timeout=timeout)
        lines = status.splitlines()
        untracked = sum(line.startswith("?? ") for line in lines)
        count = 0
        if check_unmerged_globally:
            current = await _run_git(wt_path, "rev-parse", "--abbrev-ref", "HEAD", timeout=timeout)
            if branch and branch != current:
                raise WorktreeError("Worktree branch changed")
            # --branches matches names without the refs/heads/ prefix.
            exclude = [] if current == "HEAD" else [f"--exclude={current}"]
            revs = ["HEAD", "--not", "--remotes", *exclude, "--branches"]
        elif base_commit:
            revs = [f"{base_commit}..HEAD"]
        else:
            revs = []
        if revs:
            count = int(await _run_git(wt_path, "rev-list", "--count", *revs, timeout=timeout))
            if count < 0:
                raise ValueError("Invalid commit count")
        return WorktreeChangeStatus(len(lines) - untracked, untracked, count)
    except (WorktreeError, OSError, ValueError) as exc:
        return WorktreeChangeStatus(0, 0, 0, True, str(exc))


async def remove_git_worktree(
    repo_root: Path, wt_path: Path, branch: str | None, *, timeout: float
) -> None:
    async def retry(*args: str) -> None:
        for delay in (0.05, 0.15, 0.35, None):
            try:
                await _run_git(repo_root, *args, timeout=timeout)
                return
            except WorktreeError as exc:
                if delay is None or "lock" not in str(exc).lower():
                    raise
                await asyncio.sleep(delay)

    await retry("worktree", "remove", "--force", "--", str(wt_path))
    if await asyncio.to_thread(wt_path.exists):
        await _run_git(repo_root, "worktree", "prune", timeout=timeout)
        if await asyncio.to_thread(wt_path.exists):
            raise WorktreeError(f"Worktree still exists: {wt_path}")
    if branch and branch.startswith("worktree-"):
        try:
            await retry("branch", "-D", "--", branch)
        except WorktreeError as exc:
            if "not found" not in str(exc):
                raise BranchRemovalError(
                    f"Directory removed, branch {branch} retained: {exc}"
                ) from exc
