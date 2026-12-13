"""Local commands and deferred prompts for interactive clients."""

from treejcode.commands.builtins import create_default_registry
from treejcode.commands.dispatcher import CommandDispatcher, format_command_list
from treejcode.commands.models import (
    Command,
    CommandConflictError,
    CommandContext,
    CommandError,
    CommandHandler,
    CommandSource,
    CommandType,
    CompletionCandidate,
    InvalidCommandNameError,
    NoticeLevel,
    ParsedCommand,
    UIController,
)
from treejcode.commands.parser import parse_command
from treejcode.commands.registry import CommandRegistry, normalize_command_name

__all__ = [
    "create_default_registry",
    "CommandDispatcher",
    "format_command_list",
    "CommandRegistry",
    "normalize_command_name",
    "Command",
    "CommandConflictError",
    "CommandContext",
    "CommandError",
    "CommandHandler",
    "CommandSource",
    "CommandType",
    "CompletionCandidate",
    "InvalidCommandNameError",
    "NoticeLevel",
    "ParsedCommand",
    "UIController",
    "parse_command",
]
