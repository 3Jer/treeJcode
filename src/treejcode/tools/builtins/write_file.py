"""Create or overwrite a UTF-8 text file."""

from pathlib import Path
from typing import Any

from treejcode.tools.base import BaseTool, ToolContext, ToolResult
from treejcode.tools.builtins._fs import (
    check_regular_file,
    replace_file,
    resolve_path,
    run_file_mutation,
)


def create_write_file() -> BaseTool:
    return BaseTool(
        name="WriteFile",
        description=(
            "Create a text file or replace its entire contents. Prefer WriteFile over Bash "
            "redirection with echo or cat > when writing a whole file. Use EditFile for targeted "
            "edits. Missing parent directories are created, and an existing file is overwritten; "
            "the destination cannot be a directory. Supply an absolute or workspace-relative path "
            "and content as the complete UTF-8 text to write."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Absolute or workspace-relative file path.",
                },
                "content": {"type": "string", "description": "Complete UTF-8 file content."},
            },
            "required": ["path", "content"],
            "additionalProperties": False,
        },
        category="write",
        execute_fn=_execute,
    )


async def _execute(params: dict[str, Any], ctx: ToolContext) -> ToolResult:
    return await run_file_mutation(_write, resolve_path(params["path"], ctx), params["content"])


def _write(path: Path, content: str) -> ToolResult:
    try:
        data = content.encode("utf-8")
        overwritten = True
        try:
            check_regular_file(path)
        except FileNotFoundError:
            overwritten = False
        path.parent.mkdir(parents=True, exist_ok=True)
        written = replace_file(path, data)
    except (OSError, UnicodeError) as exc:
        return ToolResult(content=f"Cannot write {path}: {exc}", is_error=True)

    return ToolResult(
        content=f"Wrote {written} bytes to {path}.",
        metadata={"path": str(path), "bytes_written": written, "overwritten": overwritten},
    )
