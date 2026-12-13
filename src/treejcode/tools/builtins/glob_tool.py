"""Find files by shell-style path patterns."""

import asyncio
import os
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from treejcode.tools.base import BaseTool, ToolContext, ToolResult
from treejcode.tools.builtins._fs import IGNORED_DIRS, resolve_path, search_target

_LIMIT = 200


def create_glob() -> BaseTool:
    return BaseTool(
        name="Glob",
        description=(
            "Find files by relative path pattern. Prefer Glob over Bash commands like find and ls "
            "for path patterns. Use Grep for file contents or ReadFile for a "
            "known file. The base must be an existing directory; common cache and dependency "
            "directories are skipped. Results are newest-first and capped at 200 files. Set "
            "pattern to a glob such as **/*.py and path to an absolute or workspace-relative "
            "directory (defaults to the workspace). Returned paths are relative to that directory."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Relative path glob supporting **."},
                "path": {"type": "string", "description": "Optional base directory."},
            },
            "required": ["pattern"],
            "additionalProperties": False,
        },
        category="read",
        execute_fn=_execute,
    )


async def _execute(params: dict[str, Any], ctx: ToolContext) -> ToolResult:
    base = resolve_path(params.get("path", "."), ctx)
    return await asyncio.to_thread(
        _glob, base, params["pattern"], ctx.search_root, ctx.single_link_only
    )


def _glob(
    base: Path, pattern: str, root: Path | None, single_link_only: bool = False
) -> ToolResult:
    target = search_target(base, root)
    if target is None or not target.is_dir():
        return ToolResult(
            content=f"Search path {base} is not an existing directory.", is_error=True
        )

    matches: dict[str, int] = {}
    # Python 3.12 treats a trailing ** as directory-only.
    file_pattern = pattern.rstrip("/")
    if not pattern.endswith("/") and file_pattern.split("/")[-1] == "**":
        file_pattern += "/*"
    else:
        file_pattern = pattern
    parts = Path(file_pattern).parts
    if root is not None and (Path(file_pattern).is_absolute() or ".." in parts):
        return ToolResult(
            content="Glob pattern must stay within its search path. Set path to change the root.",
            is_error=True,
        )
    if root is None:
        paths = base.glob(file_pattern)
    elif file_pattern.endswith("/"):
        paths = iter(())
    else:
        paths = _scoped_glob(base, parts, root)
    for path in paths:
        relative = path.relative_to(base)
        if IGNORED_DIRS.intersection(relative.parts[:-1]):
            continue
        try:
            resolved = search_target(path, root)
            if resolved is None:
                continue
            info = resolved.stat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(info.st_mode) and (not single_link_only or info.st_nlink == 1):
            matches[relative.as_posix()] = info.st_mtime_ns

    ordered = sorted(matches, key=lambda path: (-matches[path], path))
    returned = ordered[:_LIMIT]
    total = len(ordered)
    lines = returned.copy()
    if total > _LIMIT:
        lines.append(f"[Results truncated. Showing {_LIMIT} of {total} matching files.]")
    return ToolResult(
        content="\n".join(lines) if lines else f"No files matched pattern '{pattern}'.",
        metadata={"total_matches": total, "returned": len(returned), "truncated": total > _LIMIT},
    )


def _scoped_glob(base: Path, parts: tuple[str, ...], root: Path) -> Iterator[Path]:
    if not parts:
        yield base
        return
    target = search_target(base, root)
    if target is None or not target.is_dir():
        return
    part, *rest = parts
    remaining = tuple(rest)
    if part == "**":
        for directory, dirs, _ in os.walk(base):
            dirs[:] = [name for name in dirs if name not in IGNORED_DIRS]
            yield from _scoped_glob(Path(directory), remaining, root)
    else:
        for entry in base.glob(part):
            if entry.name not in IGNORED_DIRS or not remaining:
                yield from _scoped_glob(entry, remaining, root)
