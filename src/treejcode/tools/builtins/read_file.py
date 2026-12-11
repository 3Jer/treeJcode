"""Read numbered text lines from a file."""

import asyncio
from pathlib import Path
from typing import Any

from treejcode.tools.base import BaseTool, ToolContext, ToolResult
from treejcode.tools.builtins._fs import check_regular_file, is_binary_file, resolve_path


def create_read_file() -> BaseTool:
    return BaseTool(
        name="ReadFile",
        description=(
            "Read numbered lines from an existing UTF-8 text file. Prefer ReadFile over Bash "
            "commands like cat, head, and tail. Read the file before editing with EditFile. "
            "Use offset and limit to page through large files. Use Glob for paths or Grep "
            "to search content; directories and binary files cannot be read here. Request another "
            "page when the footer shows more lines. Lines over 2,000 characters are shortened. "
            "Set path to an absolute path or one relative to the workspace. Set offset to a "
            "1-based start line (default 1) and limit to the maximum line count (default 200, up "
            "to 2,000)."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Absolute or workspace-relative file path.",
                },
                "offset": {
                    "type": "integer",
                    "default": 1,
                    "minimum": 1,
                    "description": "1-based line.",
                },
                "limit": {"type": "integer", "default": 200, "minimum": 1, "maximum": 2000},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        category="read",
        execute_fn=_execute,
    )


async def _execute(params: dict[str, Any], ctx: ToolContext) -> ToolResult:
    path = resolve_path(params["path"], ctx)
    return await asyncio.to_thread(_read, path, params.get("offset", 1), params.get("limit", 200))


def _read(path: Path, offset: int, limit: int) -> ToolResult:
    lines: list[str] = []
    total = 0
    shortened = False
    try:
        check_regular_file(path)
        if is_binary_file(path):
            return ToolResult(content=f"ReadFile cannot read binary file {path}.", is_error=True)
        with path.open(encoding="utf-8") as stream:
            for total, line in enumerate(stream, start=1):
                if offset <= total < offset + limit:
                    line = line.removesuffix("\n")
                    if len(line) > 2000:
                        shortened = True
                        line = line[:2000] + "... [truncated]"
                    lines.append(f"{total}: {line}")
    except FileNotFoundError:
        return ToolResult(content=f"{path} does not exist. Verify the file path.", is_error=True)
    except (OSError, UnicodeError) as exc:
        return ToolResult(content=f"Cannot read {path} as UTF-8 text: {exc}", is_error=True)

    end = min(offset + limit - 1, total)
    if offset > total:
        lines.append(f"[Offset {offset} exceeds the file length of {total} lines.]")
    elif end < total:
        lines.append(
            f"[Showing lines {offset}-{end} of {total}. Use offset={end + 1} to read more.]"
        )
    return ToolResult(
        content="\n".join(lines),
        metadata={
            "path": str(path),
            "total_lines": total,
            "start_line": offset,
            "end_line": end,
            "truncated": shortened or end < total,
        },
    )
