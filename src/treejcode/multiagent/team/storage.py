"""Open team data relative to a pinned directory, including the atomic rename."""

import os
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from uuid import uuid4

from treejcode._disk import check_directory, check_open_file, is_private_file


@contextmanager
def _directory(path: Path, anchor: Path | None) -> Iterator[tuple[str, int | None]]:
    parent = path.parent
    if anchor:
        check_directory(anchor, parent)
    if not hasattr(os, "O_DIRECTORY") or not hasattr(os, "O_NOFOLLOW"):
        parent.mkdir(parents=True, exist_ok=True)
        if anchor:
            check_directory(anchor, parent)
        yield str(path), None
        return
    if not anchor:
        parent.mkdir(parents=True, exist_ok=True)
        anchor = parent
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(anchor, flags)
    try:
        for part in parent.relative_to(anchor).parts:
            with suppress(FileExistsError):
                os.mkdir(part, mode=0o700, dir_fd=fd)
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield path.name, fd
    finally:
        os.close(fd)


def append_log(path: Path, anchor: Path | None, content: str) -> None:
    with _directory(path, anchor) as (name, fd):
        if fd is None and os.path.lexists(path) and not is_private_file(path):
            raise OSError("Unsafe audit log")
        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_APPEND
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_NOFOLLOW", 0)
        )
        with os.fdopen(os.open(name, flags, 0o600, dir_fd=fd), "a", encoding="utf-8") as stream:
            check_open_file(stream.fileno())
            stream.write(content)


def replace_snapshot(path: Path, anchor: Path | None, content: str) -> None:
    with _directory(path, anchor) as (name, fd):
        tmp = f"{name}.{uuid4().hex}.tmp"
        raw = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
        try:
            with os.fdopen(raw, "w", encoding="utf-8") as stream:
                stream.write(content)
            os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
        except BaseException:
            with suppress(FileNotFoundError):
                os.unlink(tmp, dir_fd=fd)
            raise
