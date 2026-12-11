"""Parse permission rules, match normalized inputs, and persist local approvals."""

import json
import os
import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from treejcode.security.blacklist import split_shell_commands
from treejcode.security.models import PermissionEffect, PermissionRule, SecurityConfig
from treejcode.security.path_sandbox import (
    FILE_TOOLS,
    SEARCH_TOOLS,
    config_roots,
    resolve_sandbox_path,
)

_TOOL_NAME = re.compile(r"[A-Za-z0-9_.:*-]+")
_EFFECTS: tuple[PermissionEffect, ...] = ("deny", "ask", "allow")


class PermissionConfigError(ValueError):
    """Permission rules could not be read or validated."""


def parse_rule(rule: str, effect: PermissionEffect) -> PermissionRule:
    """Parse a bare name or a tool name followed by a parenthesized glob."""
    rule = rule.strip()
    name, delimiter, pattern = rule.partition("(")
    if not _TOOL_NAME.fullmatch(name) or not name.strip("*") or effect not in _EFFECTS:
        raise ValueError(f"Invalid permission rule: {rule!r} ({effect!r})")
    if not delimiter:
        return PermissionRule(name, "*", effect, rule)
    if not pattern.endswith(")") or not (pattern := pattern[:-1]):
        raise ValueError(f"Invalid permission rule: {rule!r}")
    depth = 0
    for char in pattern:
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth < 0:
                break
    if depth:
        raise ValueError(f"Unmatched parentheses in permission rule: {rule!r}")
    return PermissionRule(name, pattern, effect, rule)


class RuleStore:
    """The merged global, project and local rules for one workspace."""

    def __init__(self, cwd: Path, config: SecurityConfig) -> None:
        self.cwd = resolve_sandbox_path(".", cwd)
        self.config = config
        project, global_dir = config_roots(self.cwd, config)
        self._local_file = project / "permissions.local.json"
        self._base_rules = tuple(
            rule
            for path in (global_dir / "permissions.json", project / "permissions.json")
            for _, rule in _load(path)
        )
        self.rules = self._base_rules + tuple(rule for _, rule in _load(self._local_file))

    def match(
        self, tool_name: str, params: dict[str, Any], *, resolved_path: Path | None = None
    ) -> PermissionRule | None:
        """Return the strongest matching effect across all three files."""
        rules = tuple(rule for rule in self.rules if fnmatchcase(tool_name, rule.tool_name))
        if not rules:
            return None
        if tool_name == "Bash" and isinstance(command := params.get("command"), str):
            split = split_shell_commands(command)
            candidates = (command.strip(), *split.subcommands)
            for effect in ("deny", "ask"):
                if match := _first_match(rules, effect, candidates):
                    return match
            if split.has_command_substitution or not split.subcommands:
                return None
            matches = [_first_match(rules, "allow", (part,)) for part in split.subcommands]
            return matches[0] if all(matches) else None

        candidates = self._candidates(tool_name, params, resolved_path)
        return next(
            (match for effect in _EFFECTS if (match := _first_match(rules, effect, candidates))),
            None,
        )

    def _candidates(
        self, tool_name: str, params: dict[str, Any], resolved: Path | None
    ) -> tuple[str, ...]:
        if tool_name in FILE_TOOLS:
            raw = params.get("path", "." if tool_name in SEARCH_TOOLS else None)
            paths: tuple[str, ...] = ()
            if isinstance(raw, str):
                path = resolved if resolved is not None else resolve_sandbox_path(raw, self.cwd)
                if path.is_relative_to(self.cwd):
                    paths = (path.relative_to(self.cwd).as_posix(),)
                paths += (path.as_posix(),)
            if tool_name in SEARCH_TOOLS and isinstance(pattern := params.get("pattern"), str):
                return (pattern, *paths) if tool_name == "Glob" else (*paths, pattern)
            return paths
        return (json.dumps(params, sort_keys=True, ensure_ascii=False),)

    def add_local_allow(self, rule_str: str) -> None:
        """Publish a local allow rule atomically and update the in-memory rules."""
        new_rule = parse_rule(rule_str, "allow")
        with _local_rules_lock(self._local_file.parent):
            records = _load(self._local_file)
            if not any(rule == new_rule for _, rule in records):
                records.append(
                    (
                        {
                            "rule": new_rule.rule,
                            "effect": "allow",
                            "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                        },
                        new_rule,
                    )
                )
                _save(self._local_file, [entry for entry, _ in records])
            self.rules = self._base_rules + tuple(rule for _, rule in records)


def matches_pattern(candidate: str, pattern: str) -> bool:
    """Extend trailing space-star globs to match a command with no arguments."""
    if pattern.endswith(" *"):
        prefix = pattern[:-2]
        return candidate == prefix or candidate.startswith(prefix + " ")
    return fnmatchcase(candidate, pattern)


def _first_match(
    rules: tuple[PermissionRule, ...], effect: PermissionEffect, candidates: tuple[str, ...]
) -> PermissionRule | None:
    for rule in rules:
        if rule.effect != effect:
            continue
        for candidate in candidates:
            if matches_pattern(candidate, rule.pattern):
                return rule
            if (
                rule.tool_name in FILE_TOOLS
                and "/" not in rule.pattern
                and matches_pattern(Path(candidate).name, rule.pattern)
            ):
                return rule
    return None


def _load(path: Path) -> list[tuple[dict[str, Any], PermissionRule]]:
    try:
        with path.open(encoding="utf-8") as stream:
            data = json.load(stream)
        if not isinstance(data, dict) or not isinstance(entries := data.get("rules"), list):
            raise ValueError("expected a JSON object with a rules array")
        records = []
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("rule"), str):
                raise ValueError("each rule must provide a rule string and effect")
            rule = parse_rule(entry["rule"], entry.get("effect"))
            records.append((entry, rule))
        return records
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise PermissionConfigError(f"Invalid permissions file {path}: {exc}") from exc


@contextmanager
def _local_rules_lock(directory: Path) -> Iterator[None]:
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        import msvcrt

        with (directory / ".permissions.lock").open("a+b") as lock:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            yield
    else:
        import fcntl

        # The directory inode stays stable when the rules file is replaced.
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)


def _save(path: Path, entries: list[dict[str, Any]]) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=".permissions-", mode="w", encoding="utf-8", delete=False
        ) as stream:
            temporary = Path(stream.name)
            json.dump({"rules": entries}, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
