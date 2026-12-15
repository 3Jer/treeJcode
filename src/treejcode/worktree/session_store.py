"""Atomic main workspace selection, independent of the conversation WAL."""

import asyncio
import json
import os
import tempfile
from dataclasses import asdict
from pathlib import Path

from treejcode._disk import check_directory, finish_io, is_private_file
from treejcode.config import SecurityConfig

from .models import WorktreeError, WorktreeSession


def _path(root: Path, config: SecurityConfig) -> Path:
    path = root / config.project_config_dir_name / "worktree_session.json"
    check_directory(root, path.parent)
    if path.is_symlink() or (path.exists() and not is_private_file(path)):
        raise OSError("Unsafe worktree session file")
    return path


async def load_worktree_session(
    repo_root: Path, security_config: SecurityConfig
) -> WorktreeSession | None:
    def load() -> WorktreeSession | None:
        try:
            data = json.loads(_path(repo_root, security_config).read_text())
            if isinstance(data, dict) and all(
                isinstance(v, str) and "\0" not in v for v in data.values()
            ):
                return WorktreeSession(**data)
        except (ValueError, TypeError, OSError, RuntimeError):
            return None
        return None

    return await asyncio.to_thread(load)


async def save_worktree_session(
    repo_root: Path, security_config: SecurityConfig, session: WorktreeSession | None
) -> None:
    def save() -> None:
        path = _path(repo_root, security_config)
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w") as out:
                temp = Path(out.name)
                json.dump(asdict(session) if session else None, out)
            os.replace(temp, path)
        finally:
            if temp:
                temp.unlink(missing_ok=True)

    try:
        await finish_io(save)
    except OSError as exc:
        raise WorktreeError(str(exc)) from exc
