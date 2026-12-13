"""Per-client command names and aliases with atomic replacement."""

import re
from dataclasses import replace as copy_command
from threading import RLock

from treejcode.commands.models import (
    Command,
    CommandConflictError,
    CommandSource,
    CompletionCandidate,
    InvalidCommandNameError,
)

COMMAND_NAME_RE = re.compile(r"^(?:[a-z0-9][a-z0-9_-]*|\?)$", re.ASCII)


def normalize_command_name(raw: str) -> str:
    name = raw.strip().removeprefix("/").lower()
    if not COMMAND_NAME_RE.fullmatch(name):
        raise InvalidCommandNameError(f"Invalid command name: {raw!r}")
    return name


class CommandRegistry:
    def __init__(self) -> None:
        self._commands: dict[str, Command] = {}
        self._aliases: dict[str, str] = {}
        self._lock = RLock()

    def register(self, command: Command, *, replace: bool = False) -> Command:
        name = normalize_command_name(command.name)
        aliases = dict.fromkeys(map(normalize_command_name, command.aliases))
        aliases.pop(name, None)
        normalized = copy_command(command, name=name, aliases=tuple(aliases))
        with self._lock:
            for key in (name, *aliases):
                owner = self._aliases.get(key, key)
                if owner in self._commands and not (replace and owner == name):
                    raise CommandConflictError(f"/{key} is already registered by /{owner}")
            if replace:
                self.unregister(name)
            self._commands[name] = normalized
            self._aliases.update(dict.fromkeys(aliases, name))
        return normalized

    def unregister(self, name: str) -> Command | None:
        with self._lock:
            command = self._commands.pop(normalize_command_name(name), None)
            if command:
                for alias in command.aliases:
                    del self._aliases[alias]
            return command

    def unregister_by_source(self, source: CommandSource) -> tuple[Command, ...]:
        with self._lock:
            removed = tuple(c for c in self._commands.values() if c.source == source)
            for command in removed:
                self.unregister(command.name)
            return removed

    def find(self, name: str) -> Command | None:
        try:
            key = normalize_command_name(name)
        except InvalidCommandNameError:
            return None
        with self._lock:
            return self._commands.get(self._aliases.get(key, key))

    def list_commands(self, *, include_hidden: bool = False) -> tuple[Command, ...]:
        with self._lock:
            return tuple(
                sorted(
                    (c for c in self._commands.values() if include_hidden or not c.hidden),
                    key=lambda c: c.name,
                )
            )

    def complete(self, prefix: str) -> tuple[CompletionCandidate, ...]:
        prefix = prefix.removeprefix("/").lower()
        matches = []
        for cmd in self.list_commands():
            names = (cmd.name, *cmd.aliases) if prefix and prefix != cmd.name else (cmd.name,)
            for name in names:
                if name.startswith(prefix):
                    matches.append(
                        CompletionCandidate(
                            f"/{name}",
                            cmd.name,
                            cmd.aliases,
                            cmd.description,
                            is_alias=name != cmd.name,
                        )
                    )
        return tuple(sorted(matches, key=lambda c: (c.is_alias, c.insert_text)))
