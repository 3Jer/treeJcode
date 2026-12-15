"""Policy for selecting a child model, tools and nesting depth."""

from collections.abc import Sequence
from fnmatch import fnmatchcase
from typing import Any

from treejcode.config import SubAgentConfig
from treejcode.security.models import PermissionMode
from treejcode.session.models import Message
from treejcode.tools import Tool, ToolRegistry

from .fork import has_fork_boilerplate
from .models import AgentDefinition, QuerySource, SubAgentError

LEAD_ONLY_TEAM_TOOLS = frozenset({"TeamCreate", "TeamDelete", "TeamSpawn", "TeamStop", "TeamWait"})
TEAMMATE_COLLAB_TOOLS = frozenset({"TaskCreate", "TaskUpdate", "TaskList", "SendMessage"})
TEAM_ONLY_TOOLS = LEAD_ONLY_TEAM_TOOLS | TEAMMATE_COLLAB_TOOLS
ALL_SUBAGENT_DISALLOWED_TOOLS = frozenset({"LoadSkill", "TaskOutput"}) | TEAM_ONLY_TOOLS
HOOK_AGENT_ALLOWED_TOOLS = frozenset({"ReadFile", "Grep", "Glob"})
HARD_MAX_DEPTH = 2


def resolve_subagent_model(requested: str | None, *, config: SubAgentConfig) -> str | None:
    model = (requested or "").strip()
    key = model.lower()
    if not key or key == "inherit":
        return None
    for alias, value in config.model_aliases.items():
        if key == alias.lower():
            return value
    return config.fast_model if key == "fast" else model


def _matches(name: str, patterns: Sequence[str]) -> bool:
    return any(name.lower() == p.lower() or fnmatchcase(name, p) for p in patterns)


def filter_definition_tools(
    parent_tools: ToolRegistry | Sequence[Tool],
    definition: AgentDefinition,
    *,
    effective_mode: PermissionMode,
    depth: int,
    max_depth: int,
) -> frozenset[str]:
    tools = parent_tools.list_tools() if isinstance(parent_tools, ToolRegistry) else parent_tools

    def allowed(tool: Tool) -> bool:
        name = tool.name
        if name in ALL_SUBAGENT_DISALLOWED_TOOLS or _matches(name, definition.disallowed_tools):
            return False
        if name == "Agent" and (
            depth >= min(max_depth, HARD_MAX_DEPTH) or name not in (definition.tools or ())
        ):
            return False
        if (definition.read_only or effective_mode == "plan") and (
            tool.category != "read" or name == "Agent"
        ):
            return False
        return definition.tools is None or _matches(name, definition.tools)

    return frozenset(t.name for t in tools if allowed(t))


def validate_agent_invocation(
    params: dict[str, Any],
    *,
    query_source: QuerySource,
    depth: int,
    parent_messages: Sequence[Message],
    config: SubAgentConfig,
    parent_mode: PermissionMode = "default",
    effective_isolation: str | None = None,
) -> None:
    if params.get("isolation") not in (None, "", "worktree"):
        raise SubAgentError("Unsupported isolation mode; only 'worktree' is supported.")
    if (params.get("isolation") or effective_isolation) == "worktree":
        if parent_mode == "plan":
            raise SubAgentError("Worktree isolation is not allowed in plan mode.")
        if query_source == "hook_agent":
            raise SubAgentError("Hook agents cannot use worktree isolation.")
    if query_source == "hook_agent" or depth >= min(config.max_depth, HARD_MAX_DEPTH):
        raise SubAgentError("SubAgent nesting limit reached.")
    if not (params.get("subagent_type") or "").strip():
        if query_source == "fork" or has_fork_boilerplate(parent_messages):
            raise SubAgentError("Forked subagents cannot spawn another forked subagent.")
        if query_source == "subagent":
            raise SubAgentError("Definition-based subagents cannot spawn forked subagents.")


def filter_teammate_tools(
    parent_tools: ToolRegistry | Sequence[Tool],
    definition: AgentDefinition,
    *,
    effective_mode: PermissionMode,
) -> frozenset[str]:
    return (
        filter_definition_tools(
            parent_tools, definition, effective_mode=effective_mode, depth=1, max_depth=1
        )
        - {"Agent", "TaskOutput"}
        - TEAM_ONLY_TOOLS
    )
