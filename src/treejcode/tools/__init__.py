"""Public tool execution interfaces."""

from treejcode.tools.base import (
    BaseTool,
    Tool,
    ToolCategory,
    ToolContext,
    ToolMiddleware,
    ToolNext,
    ToolResult,
)
from treejcode.tools.builtins import (
    create_bash,
    create_edit_file,
    create_glob,
    create_grep,
    create_read_file,
    create_write_file,
)
from treejcode.tools.registry import ToolRegistry

__all__ = [
    "BaseTool",
    "Tool",
    "ToolCategory",
    "ToolContext",
    "ToolMiddleware",
    "ToolNext",
    "ToolRegistry",
    "ToolResult",
    "setup_default_tools",
]


def setup_default_tools(
    registry: ToolRegistry,
    *,
    allow_write: bool = True,
    allow_bash: bool = True,
    bash_timeout_ms: int = 120_000,
) -> ToolRegistry:
    registry.register(create_read_file())
    registry.register(create_write_file(), enabled=allow_write)
    registry.register(create_edit_file(), enabled=allow_write)
    registry.register(create_bash(bash_timeout_ms), enabled=allow_bash)
    registry.register(create_glob())
    registry.register(create_grep())
    return registry
