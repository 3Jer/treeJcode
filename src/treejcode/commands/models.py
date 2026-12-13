from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from treejcode.commands.registry import CommandRegistry
    from treejcode.core.agent_loop import AgentLoop

type CommandSource = Literal["builtin", "skill"]
type CommandType = Literal["local", "local-ui", "prompt"]
type NoticeLevel = Literal["info", "warning", "error"]
type CommandHandler = Callable[["CommandContext"], Awaitable[None]]


class CommandError(ValueError):
    """Base error for command registration or validation failures."""


class InvalidCommandNameError(CommandError):
    """A command name or alias does not satisfy naming rules."""


class CommandConflictError(CommandError):
    """A command name or alias collides with an existing registration."""


@dataclass(frozen=True, slots=True)
class ParsedCommand:
    name: str  # normalized lowercase command token without leading "/" ("" if input was bare "/")
    args: str  # trimmed argument string (may span multiple lines)
    raw_input: str


@dataclass(frozen=True, slots=True)
class CompletionCandidate:
    insert_text: str  # e.g. "/compact" or "/c"
    command_name: str  # canonical name without "/"
    aliases: tuple[str, ...]
    description: str
    is_alias: bool = False


class UIController(Protocol):
    def add_system_message(self, text: str, *, level: NoticeLevel = "info") -> None: ...
    async def clear_transcript(self) -> None: ...
    async def sync_transcript(self) -> None: ...
    def send_user_message(self, prompt: str, *, display_text: str | None = None) -> None: ...
    def invoke_skill(
        self, skill_name: str, args: str = "", *, display_text: str | None = None
    ) -> None: ...
    def refresh_status(self) -> None: ...


@dataclass(slots=True)
class CommandContext:
    command_name: str
    raw_args: str
    agent: AgentLoop
    registry: CommandRegistry
    ui: UIController
    cancel_event: asyncio.Event | None = None


@dataclass(frozen=True, slots=True)
class Command:
    name: str
    description: str
    type: CommandType
    handler: CommandHandler
    aliases: tuple[str, ...] = ()
    usage: str = ""
    details: str = ""
    arg_prompt: str = ""
    hidden: bool = False
    cancellable: bool = False
    source: CommandSource = "builtin"
