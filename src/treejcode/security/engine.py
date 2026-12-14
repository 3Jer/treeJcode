"""Application permission policy, evaluated in defense-layer order."""

import re
import shlex
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from treejcode.security.blacklist import dangerous_command, split_shell_commands
from treejcode.security.models import PermissionDecision, PermissionMode
from treejcode.security.path_sandbox import (
    FILE_TOOLS,
    SEARCH_TOOLS,
    PathResolutionError,
    allowed_roots,
    is_agent_write_target,
    is_sensitive_target,
    is_skill_write_target,
    resolve_sandbox_path,
)
from treejcode.security.rules import RuleStore, matches_pattern, parse_rule
from treejcode.tools.base import Tool, ToolContext

_SUBCOMMAND_CLIS = frozenset(
    [
        "git",
        "uv",
        "pytest",
        "npm",
        "pnpm",
        "yarn",
        "cargo",
        "docker",
        "kubectl",
        "pip",
        "python",
        "python3",
        "ruff",
        "make",
    ]
)
_SAFE_COMMAND_PREFIX = re.compile(r"[\w./+-]+(?: [\w./+-]+)?")


class PermissionEngine:
    """Evaluate L0–L4 against a workspace's configuration and learned rules."""

    def __init__(
        self,
        store: RuleStore,
        *,
        plan_file: str = "plan.md",
        read_only_roots: Callable[[], Sequence[Path]] | Sequence[Path] = (),
    ) -> None:
        self.store = store
        self._plan_file = plan_file
        self._read_only_roots = read_only_roots

    def _effective_read_only_roots(self, cwd: Path) -> tuple[Path, ...]:
        roots = self._read_only_roots
        return tuple(cwd / root for root in (roots() if callable(roots) else roots))

    def evaluate(
        self,
        tool: Tool,
        params: dict[str, Any],
        ctx: ToolContext,
        mode: PermissionMode,
        *,
        sandbox_auto_allow_active: bool,
    ) -> PermissionDecision:
        """Decide whether a tool call should run, ask, or be denied."""
        decision = self._evaluate(
            tool, params, ctx, mode, sandbox_auto_allow_active=sandbox_auto_allow_active
        )
        if mode == "dontAsk" and decision.action == "ask":
            return replace(
                decision,
                action="deny",
                suggested_rule=None,
                reason=f"{decision.reason} (denied automatically in dontAsk mode)",
            )
        return decision

    def _evaluate(
        self,
        tool: Tool,
        params: dict[str, Any],
        ctx: ToolContext,
        mode: PermissionMode,
        *,
        sandbox_auto_allow_active: bool,
    ) -> PermissionDecision:
        path = params.get("path", "." if tool.name in SEARCH_TOOLS else None)
        target = None
        out_of_sandbox = False
        skill_write = agent_write = False
        try:
            if isinstance(path, str) and (tool.category == "write" or tool.name in FILE_TOOLS):
                target = resolve_sandbox_path(path, ctx.cwd)
                if tool.category == "write" and is_sensitive_target(
                    path, target, ctx.cwd, self.store.config
                ):
                    return PermissionDecision(
                        "deny", "sensitive_path", f"Refused write to protected path {path!r}."
                    )
                if tool.category == "write":
                    agent_write = is_agent_write_target(path, target, ctx.cwd, self.store.config)
                    skill_write = is_skill_write_target(path, target, ctx.cwd, self.store.config)
            if (
                tool.name == "Bash"
                and isinstance(command := params.get("command"), str)
                and (label := dangerous_command(command))
            ):
                return PermissionDecision(
                    "deny",
                    "blacklist",
                    f"Refused dangerous command matching safety blacklist ({label}): {command}",
                )
            if target is not None and tool.name in FILE_TOOLS and mode != "bypassPermissions":
                roots = allowed_roots(ctx.cwd, self.store.config)
                if tool.category == "read":
                    roots += self._effective_read_only_roots(ctx.cwd)
                out_of_sandbox = not any(target.is_relative_to(root) for root in roots)
            rule = self.store.match(tool.name, params, resolved_path=target)
            if mode == "plan" and tool.category == "write":
                plan_target = resolve_sandbox_path(self._plan_file, ctx.cwd)
            else:
                plan_target = None
        except (PathResolutionError, RecursionError) as exc:
            layer = "sensitive_path" if tool.category == "write" else "path_sandbox"
            return PermissionDecision("deny", layer, str(exc))

        if rule is not None and rule.effect == "deny":
            return PermissionDecision(
                "deny", "rule", f"Matched deny rule {rule.rule}.", matched_rule=rule.rule
            )
        rewritten = {**params, "path": str(target)} if target is not None else None
        if (
            mode == "plan"
            and tool.category != "read"
            and not (tool.name.startswith("mcp__") and rule is not None)
            and (
                tool.name not in ("WriteFile", "EditFile")
                or target is None
                or target != plan_target
            )
        ):
            return PermissionDecision(
                "deny",
                "mode",
                f"Tool '{tool.name}' is not allowed in plan mode for this input. "
                f"Plan mode only allows writing to '{self._plan_file}'.",
            )
        if skill_write or agent_write:
            directory = "skills" if skill_write else "agents"
            return PermissionDecision(
                "ask",
                "sensitive_path",
                f"Writing to protected {directory} directory {path!r} "
                "requires explicit confirmation.",
                suggested_rule=None,
                rewritten_params=rewritten,
                out_of_sandbox=True,
            )
        if mode == "bypassPermissions":
            return PermissionDecision(
                "allow", "mode", "Allowed by bypassPermissions mode.", rewritten_params=rewritten
            )
        if out_of_sandbox:
            return PermissionDecision(
                "ask",
                "path_sandbox",
                f"Path {str(target)!r} is outside the allowed roots.",
                rewritten_params=rewritten,
                out_of_sandbox=True,
            )
        if rule is not None:
            return PermissionDecision(
                rule.effect,
                "rule",
                f"Matched {rule.effect} rule {rule.rule}.",
                matched_rule=rule.rule,
                rewritten_params=rewritten,
            )
        if (
            sandbox_auto_allow_active
            and tool.name == "Bash"
            and mode in ("default", "acceptEdits", "dontAsk")
        ):
            return PermissionDecision(
                "allow", "os_sandbox_auto_allow", "Bash will run in the OS sandbox."
            )
        if (
            tool.category == "read"
            or mode == "plan"
            or (tool.category == "write" and mode == "acceptEdits")
        ):
            return PermissionDecision(
                "allow", "mode", f"Allowed by {mode} mode.", rewritten_params=rewritten
            )
        return PermissionDecision(
            "ask",
            "mode",
            f"{tool.name} requires approval in {mode} mode.",
            suggested_rule=self._suggest_rule(tool, params, target),
            rewritten_params=rewritten,
        )

    def _suggest_rule(self, tool: Tool, params: dict[str, Any], target: Path | None) -> str | None:
        if tool.name.startswith("mcp__") and "*" not in tool.name:
            try:
                return parse_rule(tool.name, "allow").rule
            except ValueError:
                return None
        if tool.name == "Bash" and isinstance(command := params.get("command"), str):
            return _suggest_bash(command)
        if target is None or not target.is_relative_to(self.store.cwd):
            return None
        relative = target.relative_to(self.store.cwd)
        directory_scope = tool.category == "write" and relative.parent != Path(".")
        scope = relative.parent if directory_scope else relative
        pattern = re.sub(r"([*?\[])", r"[\1]", scope.as_posix())
        if directory_scope:
            pattern += "/*"
        rule = f"{tool.name}({pattern})"
        try:
            parse_rule(rule, "allow")
        except ValueError:
            return None
        return rule


def _suggest_bash(command: str) -> str | None:
    split = split_shell_commands(command)
    if split.has_command_substitution or split.has_redirection or len(split.subcommands) != 1:
        return None
    try:
        tokens = shlex.split(split.subcommands[0])
    except ValueError:
        return None
    if not tokens:
        return None
    words = 1
    if tokens[0] in _SUBCOMMAND_CLIS and len(tokens) >= 2 and not tokens[1].startswith("-"):
        words = 2
    prefix = " ".join(tokens[:words])
    if not _SAFE_COMMAND_PREFIX.fullmatch(prefix):
        return None
    pattern = prefix + " *"
    return f"Bash({pattern})" if matches_pattern(split.subcommands[0], pattern) else None
