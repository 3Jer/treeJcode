"""Immutable delegation inputs and outcomes, with per-session task records."""

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from treejcode.core.events import FinishReason
from treejcode.security.models import PermissionMode
from treejcode.session.models import Message, TokenUsage

type IsolationMode = Literal["worktree"]
type QuerySource = Literal["main", "subagent", "fork", "hook_agent", "teammate"]
type AgentSource = Literal["project", "user", "builtin"]
type SubAgentContextMode = Literal["fresh", "fork"]
type SubAgentTaskStatus = Literal["running", "completed", "failed", "cancelled"]


class SubAgentError(RuntimeError):
    """Invalid subagent definition, invocation, or runtime constraint."""


@dataclass(frozen=True, slots=True)
class AgentDefinition:
    name: str
    description: str
    system_prompt: str
    source: AgentSource
    source_path: Path | None = None
    tools: tuple[str, ...] | None = None
    disallowed_tools: tuple[str, ...] = ()
    model: str | None = None
    permission_mode: PermissionMode | None = None
    max_turns: int | None = None
    background: bool = False
    read_only: bool = False
    overridden_from: tuple[AgentSource, ...] = ()
    isolation: IsolationMode | None = None


@dataclass(frozen=True, slots=True)
class AgentLoadWarning:
    path: Path
    source: AgentSource
    reason: str
    agent_name: str | None = None


@dataclass(frozen=True, slots=True)
class AgentDiscoveryResult:
    definitions: dict[str, AgentDefinition]
    warnings: tuple[AgentLoadWarning, ...]


@dataclass(frozen=True, slots=True)
class ForkParentSnapshot:
    system_prompt: str
    tools: tuple[dict[str, Any], ...]
    messages: tuple[Message, ...]


@dataclass(frozen=True, slots=True)
class SubAgentSpawnSpec:
    task_id: str
    agent_type: str
    description: str
    prompt: str
    context_mode: SubAgentContextMode
    query_source: QuerySource
    depth: int
    background: bool
    max_turns: int
    permission_mode: PermissionMode | None
    model_override: str | None
    system_prompt: str
    allowed_tool_names: frozenset[str] | None
    fork_snapshot: ForkParentSnapshot | None = None
    seeded_messages: tuple[Message, ...] = ()
    enable_hooks: bool = True
    isolation: IsolationMode | None = None
    worktree_name: str | None = None
    worktree_path: Path | None = None
    worktree_branch: str | None = None
    worktree_read_only_roots: tuple[Path, ...] = ()


@dataclass(frozen=True, slots=True)
class SubAgentOutcome:
    task_id: str
    agent_type: str
    description: str
    status: Literal["completed", "failed", "cancelled"]
    final_text: str
    finish_reason: FinishReason
    iterations: int
    usage: TokenUsage
    error: str = ""
    worktree_path: str | None = None
    worktree_branch: str | None = None


@dataclass(slots=True)
class SubAgentRunRecord:
    task_id: str
    agent_type: str
    description: str
    background: bool
    status: SubAgentTaskStatus
    started_at_ms: int
    finished_at_ms: int | None = None
    iterations: int = 0
    final_text: str = ""
    error: str = ""
    worktree_path: str | None = None
    worktree_branch: str | None = None
    usage: TokenUsage = field(default_factory=TokenUsage)
    finish_reason: FinishReason | None = None
    task: asyncio.Task[SubAgentOutcome] | None = None
    cancel_event: asyncio.Event | None = None


@dataclass(frozen=True, slots=True)
class TaskNotification:
    task_id: str
    agent_type: str
    description: str
    status: Literal["completed", "failed", "cancelled"]
    summary: str
    iterations: int
    error: str = ""
    worktree_path: str | None = None
    worktree_branch: str | None = None
