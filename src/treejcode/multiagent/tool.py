"""Tools bound to one loop's live execution context."""

import asyncio
from collections.abc import Callable
from typing import Any

from treejcode.tools import BaseTool, ToolContext, ToolResult

from .manager import SubAgentManager


class AgentTool(BaseTool):
    def __init__(
        self, manager: SubAgentManager, context: Callable[[], dict[str, Any]] = dict
    ) -> None:
        async def invoke(params: dict[str, Any], ctx: ToolContext) -> ToolResult:
            return await manager.invoke(params, **context())

        super().__init__(
            "Agent",
            "Delegate a task to a specialist or fork the current conversation.",
            {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "Complete task instructions for the subagent.",
                    },
                    "description": {
                        "type": "string",
                        "description": "Short 3-8 word summary of the delegated task.",
                    },
                    "subagent_type": {
                        "type": "string",
                        "description": "Named specialist from the available agents catalog; "
                        "omit to fork current conversation in the background.",
                    },
                    "model": {
                        "type": "string",
                        "description": "Optional model override or alias (definition mode only; "
                        "ignored/inherited in fork mode to preserve prompt cache).",
                    },
                    "run_in_background": {
                        "type": "boolean",
                        "description": "Run asynchronously in the background. "
                        "Fork mode always runs in background.",
                    },
                    "max_turns": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Optional maximum iterations for this subagent run.",
                    },
                    "isolation": {
                        "type": "string",
                        "enum": ["worktree"],
                        "description": "Optional filesystem isolation mode. Set to 'worktree' "
                        "to run the subagent in a temporary isolated Git Worktree.",
                    },
                },
                "required": ["prompt", "description"],
                "additionalProperties": False,
            },
            "read",
            invoke,
        )


class TaskOutputTool(BaseTool):
    def __init__(
        self, manager: SubAgentManager, cancel: Callable[[], asyncio.Event | None] = lambda: None
    ) -> None:
        async def output(params: dict[str, Any], ctx: ToolContext) -> ToolResult:
            return await manager.get_task_output(**params, cancel_event=cancel())

        super().__init__(
            "TaskOutput",
            "Poll or wait for a background agent result.",
            {
                "type": "object",
                "properties": {
                    "task_id": {
                        "type": "string",
                        "description": "Background subagent task_id returned by Agent.",
                    },
                    "block": {
                        "type": "boolean",
                        "description": "Wait for completion (default true) or return "
                        "current status immediately.",
                    },
                    "timeout_seconds": {
                        "type": "number",
                        "minimum": 0.1,
                        "description": "Optional max seconds to wait when block=true.",
                    },
                },
                "required": ["task_id"],
                "additionalProperties": False,
            },
            "read",
            output,
        )
