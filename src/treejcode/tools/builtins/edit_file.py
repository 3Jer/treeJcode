"""Replace exact text in an existing file."""

from pathlib import Path
from typing import Any

from treejcode.tools.base import BaseTool, ToolContext, ToolResult
from treejcode.tools.builtins._fs import (
    check_regular_file,
    is_binary_file,
    replace_file,
    resolve_path,
    run_file_mutation,
)


def create_edit_file() -> BaseTool:
    return BaseTool(
        name="EditFile",
        description=(
            "Replace exact text in an existing UTF-8 file while preserving its line endings. "
            "Prefer EditFile over Bash commands like sed and awk for targeted edits. "
            "Use WriteFile to create a file or replace it entirely. "
            "Read the file with ReadFile first to confirm exact text and context. "
            "Supply an absolute or workspace-relative "
            "path, a non-empty old_string and a different new_string. One match is required unless "
            "replace_all is true, in which case all exact occurrences are replaced."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Absolute or workspace-relative file path.",
                },
                "old_string": {"type": "string", "description": "Exact text to match."},
                "new_string": {"type": "string", "description": "Replacement text."},
                "replace_all": {"type": "boolean", "default": False},
            },
            "required": ["path", "old_string", "new_string"],
            "additionalProperties": False,
        },
        category="write",
        execute_fn=_execute,
    )


async def _execute(params: dict[str, Any], ctx: ToolContext) -> ToolResult:
    return await run_file_mutation(
        _edit,
        resolve_path(params["path"], ctx),
        params["old_string"],
        params["new_string"],
        params.get("replace_all", False),
    )


def _edit(path: Path, old: str, new: str, replace_all: bool) -> ToolResult:
    if not old:
        return ToolResult(content="old_string cannot be empty.", is_error=True)
    if old == new:
        return ToolResult(content="old_string and new_string are identical.", is_error=True)

    try:
        check_regular_file(path)
        if is_binary_file(path):
            return ToolResult(content=f"EditFile cannot edit binary file {path}.", is_error=True)
        text = path.read_bytes().decode("utf-8")
        if "\r\n" in text and text.count("\r\n") == text.count("\n"):
            old = _with_crlf(old)
            new = _with_crlf(new)
            if old == new:
                return ToolResult(content="old_string and new_string are identical.", is_error=True)

        count = text.count(old)
        if count == 0:
            return ToolResult(
                content=f"No matches in {path}. Re-read the file and verify the exact text.",
                is_error=True,
            )
        if count > 1 and not replace_all:
            return ToolResult(
                content=f"Found {count} matches in {path}. Add context or set replace_all=True.",
                is_error=True,
            )
        replace_file(path, text.replace(old, new).encode("utf-8"))
    except (OSError, UnicodeError) as exc:
        return ToolResult(content=f"Cannot edit {path}: {exc}", is_error=True)

    return ToolResult(
        content=f"Made {count} replacement(s) in {path}.",
        metadata={"path": str(path), "replacements": count},
    )


def _with_crlf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\n", "\r\n")
