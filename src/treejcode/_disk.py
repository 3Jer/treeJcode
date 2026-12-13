"""Bound project data paths and drain in-flight writes before releasing locks."""

import asyncio
import os
import stat
from collections.abc import Callable
from pathlib import Path


def check_directory(cwd: Path, directory: Path) -> None:
    if (
        not directory.is_relative_to(cwd)
        or ".." in directory.relative_to(cwd).parts
        or directory.resolve() != cwd.resolve() / directory.relative_to(cwd)
    ):
        raise OSError(f"Unsafe project data directory: {directory}")


def is_private_file(path: Path) -> bool:
    """A project data file must not alias another file via a hard or symbolic link."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def check_open_file(fd: int) -> None:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise OSError("Expected a single-link regular file")


async def finish_io[T](operation: Callable[[], T]) -> T:
    """Defer cancellation until the caller can commit the matching in-memory state."""
    job = asyncio.create_task(asyncio.to_thread(operation))
    interrupted = False
    try:
        while not job.done():
            try:
                await asyncio.shield(job)
            except asyncio.CancelledError:
                interrupted = True
        return job.result()
    finally:
        if interrupted and (task := asyncio.current_task()):
            task.cancel()
