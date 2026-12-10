"""Tool middleware for the active agent's plan mode."""

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

from treejcode.config import AgentMode
from treejcode.tools.base import Tool, ToolContext, ToolNext, ToolResult


def _allowed_target(target: Path, allowed: Path) -> Path | None:
    resolved = target.resolve()
    return resolved if resolved == allowed.resolve() else None


class PlanModeMiddleware:
    def __init__(self, *, get_mode: Callable[[], AgentMode], plan_file: str = "plan.md") -> None:
        self._get_mode = get_mode
        self._plan_file = plan_file

    async def __call__(
        self,
        tool: Tool,
        params: dict[str, Any],
        ctx: ToolContext,
        call_next: ToolNext,
    ) -> ToolResult:
        if self._get_mode() == "default" or tool.category == "read":
            return await call_next(tool, params, ctx)
        if tool.name in ("WriteFile", "EditFile"):
            if not isinstance(params, dict) or not isinstance(path := params.get("path"), str):
                return await call_next(tool, params, ctx)
            try:
                allowed = await asyncio.to_thread(
                    _allowed_target, ctx.cwd / path, ctx.cwd / self._plan_file
                )
            except (OSError, RuntimeError, ValueError):
                allowed = None
            if allowed is not None:
                return await call_next(tool, {**params, "path": str(allowed)}, ctx)
            return ToolResult(
                content=f"Plan mode only allows writing to '{self._plan_file}'. "
                f"Refused write to '{path}'.",
                is_error=True,
            )
        return ToolResult(
            content=f"Tool '{tool.name}' is not allowed in plan mode. Use read-only tools "
            f"or write the plan to '{self._plan_file}'.",
            is_error=True,
        )
