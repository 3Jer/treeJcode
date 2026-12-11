"""Search text files with a regular expression."""

import asyncio
import re
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from treejcode.tools.base import BaseTool, ToolContext, ToolResult
from treejcode.tools.builtins._fs import is_binary_file, iter_files, resolve_path

_LIMIT = 100
_LINE_LIMIT = 500


def create_grep() -> BaseTool:
    return BaseTool(
        name="Grep",
        description=(
            "Search text lines with a regular expression. Prefer Grep over Bash commands like "
            "grep and rg when searching text across files. Use Glob to find paths by name or "
            "ReadFile to page through a known file. The file or directory must exist. Binary files "
            "and common cache and dependency directories are skipped. Results are capped at 100 "
            "hits, and excerpts over 500 characters are shortened. Set pattern to a regex, path "
            "to an absolute or workspace-relative location (default workspace), include to an "
            "optional filename glob, and case_sensitive to false for case-insensitive matches. "
            "Line numbers are 1-based."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Python regular expression."},
                "path": {"type": "string", "description": "Optional file or directory."},
                "include": {"type": "string", "description": "Optional filename glob, e.g. *.py."},
                "case_sensitive": {"type": "boolean", "default": True},
            },
            "required": ["pattern"],
            "additionalProperties": False,
        },
        category="read",
        execute_fn=_execute,
    )


async def _execute(params: dict[str, Any], ctx: ToolContext) -> ToolResult:
    path = resolve_path(params.get("path", "."), ctx)
    return await asyncio.to_thread(
        _grep, path, params["pattern"], params.get("include"), params.get("case_sensitive", True)
    )


def _grep(path: Path, pattern: str, include: str | None, case_sensitive: bool) -> ToolResult:
    try:
        regex = re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)
    except re.error as exc:
        return ToolResult(content=f"Invalid regex: {exc}", is_error=True)

    if path.is_file():
        base, files = path.parent, (path,)
    elif path.is_dir():
        base, files = path, iter_files(path)
    else:
        return ToolResult(
            content=f"Search path {path} is not an existing file or directory.", is_error=True
        )

    hits: list[str] = []
    total = 0
    for file in files:
        if include is not None and not fnmatchcase(file.name, include):
            continue
        if not file.is_file() or is_binary_file(file):
            continue
        relative = file.relative_to(base).as_posix()
        with file.open(encoding="utf-8", errors="replace") as stream:
            for number, line in enumerate(stream, start=1):
                line = line.removesuffix("\n")
                if not regex.search(line):
                    continue
                total += 1
                if total <= _LIMIT:
                    excerpt = line
                    if len(line) > _LINE_LIMIT:
                        excerpt = line[:_LINE_LIMIT] + "... [truncated]"
                    hits.append(f"{relative}:{number}:{excerpt}")

    returned = len(hits)
    if total > _LIMIT:
        hits.append(f"[Results truncated. Showing {_LIMIT} of {total} matching lines.]")
    return ToolResult(
        content="\n".join(hits) if hits else "No matches found.",
        metadata={"total_matches": total, "returned": returned, "truncated": total > _LIMIT},
    )
