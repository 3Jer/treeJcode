"""Shared work directory and filesystem conventions."""

import asyncio
import os
import stat
from collections.abc import Callable, Iterator
from pathlib import Path
from uuid import uuid4

from treejcode.tools.base import ToolContext

IGNORED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
    }
)


def resolve_path(path: str, ctx: ToolContext) -> Path:
    return ctx.cwd / path


def search_target(path: Path, root: Path | None) -> Path | None:
    """Resolve a search entry within the scope supplied by the caller."""
    if root is None:
        return path
    try:
        target = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    return target if target.is_relative_to(root) else None


async def run_file_mutation[T, **P](
    mutate: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs
) -> T:
    worker = asyncio.create_task(asyncio.to_thread(mutate, *args, **kwargs))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        # A running thread cannot be cancelled. Finish publishing or cleaning up before
        # allowing another tool or turn to modify the same file.
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not worker.cancelled():
            worker.exception()
        raise


def is_binary_file(path: Path) -> bool:
    with path.open("rb") as stream:
        return b"\x00" in stream.read(8192)


def check_regular_file(path: Path) -> None:
    mode = path.stat().st_mode
    if stat.S_ISDIR(mode):
        raise IsADirectoryError(f"{path} is a directory. Specify a file path.")
    if not stat.S_ISREG(mode):
        raise OSError(f"{path} is not a regular file.")


def replace_file(path: Path, data: bytes) -> int:
    """Publish a complete write while retaining the contents on failure."""
    target = path.resolve() if path.is_symlink() else path
    try:
        mode = target.stat().st_mode & 0o777
    except FileNotFoundError:
        mode = None

    temporary = target.with_name(f".treejcode-{uuid4().hex}.tmp")
    stream = temporary.open("xb")
    try:
        with stream as staged:
            written = staged.write(data)
            if written != len(data):
                raise OSError("Incomplete file write.")
        if mode is not None:
            temporary.chmod(mode)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return written


def iter_files(root: Path) -> Iterator[Path]:
    for directory, dirs, files in os.walk(root):
        dirs[:] = sorted(name for name in dirs if name not in IGNORED_DIRS)
        for name in sorted(files):
            yield Path(directory) / name
