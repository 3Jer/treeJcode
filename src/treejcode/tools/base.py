"""Contracts for asynchronous tools and execution middleware."""

from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

type ToolCategory = Literal["read", "write", "command"]


@dataclass(slots=True)
class PreparedCommand:
    argv: tuple[str, ...] | None = None
    shell_command: str | None = None
    cwd: Path | None = None
    pass_fds: tuple[int, ...] = ()
    cleanup: Callable[[], None] | None = None


class CommandWrapper(Protocol):
    async def prepare(self, command: str, cwd: Path) -> PreparedCommand: ...


@dataclass(frozen=True, slots=True)
class ToolContext:
    cwd: Path
    command_wrapper: CommandWrapper | None = None
    search_root: Path | None = None
    single_link_only: bool = False


class ToolResult(BaseModel):
    content: str
    is_error: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


class Tool(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def description(self) -> str: ...

    @property
    def input_schema(self) -> dict[str, Any]: ...

    @property
    def category(self) -> ToolCategory: ...

    @property
    def is_concurrency_safe(self) -> bool: ...

    def to_schema(self) -> dict[str, Any]: ...

    async def execute(self, params: dict[str, Any], ctx: ToolContext) -> ToolResult: ...


class BaseTool:
    def __init__(
        self,
        name: str,
        description: str,
        input_schema: dict[str, Any],
        category: ToolCategory,
        execute_fn: Callable[[dict[str, Any], ToolContext], Awaitable[ToolResult]],
        is_concurrency_safe: bool | None = None,
    ) -> None:
        self.name = name
        self.description = description
        self.input_schema = input_schema
        self.category = category
        self.is_concurrency_safe = (
            category == "read" if is_concurrency_safe is None else is_concurrency_safe
        )
        self._execute_fn = execute_fn

    def to_schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": deepcopy(self.input_schema),
        }

    async def execute(self, params: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return await self._execute_fn(params, ctx)


type ToolNext = Callable[[Tool, dict[str, Any], ToolContext], Awaitable[ToolResult]]


class ToolMiddleware(Protocol):
    async def __call__(
        self,
        tool: Tool,
        params: dict[str, Any],
        ctx: ToolContext,
        call_next: ToolNext,
    ) -> ToolResult: ...
