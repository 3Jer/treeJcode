"""The consolidation worker gets only these scoped Python file tools."""

import asyncio
from pathlib import Path
from typing import Any

from treejcode._disk import check_directory, finish_io, is_private_file
from treejcode.memory.store import MemoryStore, validate_filename
from treejcode.security.path_sandbox import resolve_sandbox_path
from treejcode.tools import BaseTool, ToolContext, ToolRegistry, ToolResult
from treejcode.tools.builtins import (
    create_edit_file,
    create_glob,
    create_grep,
    create_read_file,
    create_write_file,
)


def _resolve(store: MemoryStore, tool: BaseTool, raw: str) -> tuple[Path, Path]:
    path = resolve_sandbox_path(raw, store.cwd)
    for directory in (store.memory_dir, store.memory_dir.parent / "sessions"):
        check_directory(store.cwd, directory)
        root = directory.resolve()
        if not path.is_relative_to(root):
            continue
        if path.exists() and not path.is_dir() and not is_private_file(path):
            break
        if tool.category == "write":
            if directory != store.memory_dir or path.parent != root:
                break
            if path.name != "MEMORY.md" or tool.name == "DeleteMemoryFile":
                validate_filename(path.name)
        return path, root
    raise ValueError("Path outside consolidation scope")


def _scoped(store: MemoryStore, tool: BaseTool) -> BaseTool:
    async def execute(params: dict[str, Any], ctx: ToolContext) -> ToolResult:
        path, root = await asyncio.to_thread(_resolve, store, tool, params.get("path", "."))
        return await tool.execute(
            {**params, "path": str(path)},
            ToolContext(store.cwd, search_root=root, single_link_only=True),
        )

    return BaseTool(tool.name, tool.description, tool.input_schema, tool.category, execute)


async def _delete(params: dict[str, Any], ctx: ToolContext) -> ToolResult:
    path = Path(params["path"])
    await finish_io(path.unlink)
    return ToolResult(content=f"Deleted {path.name}")


def create_jailed_registry(store: MemoryStore) -> ToolRegistry:
    registry = ToolRegistry()
    delete = BaseTool(
        "DeleteMemoryFile",
        "Delete an obsolete memory file by its workspace path.",
        {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
            "additionalProperties": False,
        },
        "write",
        _delete,
    )
    for tool in (
        create_read_file(),
        create_glob(),
        create_grep(),
        create_write_file(),
        create_edit_file(),
        delete,
    ):
        registry.register(_scoped(store, tool))
    return registry
