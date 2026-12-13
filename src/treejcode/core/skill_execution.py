"""Shared execution of a forked SOP, with an isolated history and a borrowed client."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING

from treejcode.core.events import AgentErrorEvent, AgentEvent, LoopCompleteEvent
from treejcode.tools import ToolResult

if TYPE_CHECKING:
    from treejcode.core.agent_loop import AgentLoop


def is_tool_allowed(tool_name: str, allowed_tools: frozenset[str] | None) -> bool:
    return allowed_tools is None or any(fnmatchcase(tool_name, p) for p in allowed_tools)


@dataclass(slots=True)
class ForkSkillRunner:
    child: AgentLoop
    name: str
    prompt: str

    def events(self, cancel_event: asyncio.Event | None) -> AsyncGenerator[AgentEvent, None]:
        return self.child.run(self.prompt, cancel_event=cancel_event)

    async def result(self, cancel_event: asyncio.Event | None) -> ToolResult:
        error = "Unknown error"
        async with aclosing(self.events(cancel_event)) as events:
            async for event in events:
                if isinstance(event, AgentErrorEvent):
                    error = event.message
                if not isinstance(event, LoopCompleteEvent):
                    continue
                if event.finish_reason == "cancelled":
                    raise asyncio.CancelledError
                if event.finish_reason == "error" and not event.final_text:
                    break
                return ToolResult(
                    content=event.final_text or "[Forked skill completed with no text output]",
                    metadata={"skill": self.name, "mode": "fork", "iterations": event.iterations},
                )
        return ToolResult(content=f"Forked skill '{self.name}' failed: {error}", is_error=True)
