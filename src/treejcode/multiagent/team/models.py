import re
from dataclasses import dataclass, field
from pathlib import Path
from time import time_ns
from typing import Literal

from treejcode.core.prompt import ReminderProvider
from treejcode.security.models import PermissionMode
from treejcode.session.models import TokenUsage
from treejcode.tools import Tool

type TeammateStatus = Literal["working", "idle"]
type TeamTaskStatus = Literal["pending", "in_progress", "completed", "cancelled"]
type MessageKind = Literal["message", "idle_notice", "error_notice"]


class TeamError(RuntimeError):
    """Invalid team operation or input."""


def now_ms() -> int:
    return time_ns() // 1_000_000


def validate_team_name(name: str) -> str:
    name = name.strip()
    if (
        not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,23}", name)
        or ".." in name
        or name.endswith((".", ".lock"))
    ):
        raise TeamError(f"Invalid team name: {name!r}")
    return name


def validate_member_name(name: str) -> str:
    name = name.strip()
    if name in {"lead", "teamlead", "all", "*"} or not re.fullmatch(
        r"[a-z0-9][a-z0-9_-]{0,23}", name
    ):
        raise TeamError(f"Invalid or reserved teammate name: {name!r}")
    return name


@dataclass(frozen=True, slots=True)
class TeamInfo:
    name: str
    description: str
    created_at_ms: int
    root_dir: Path


@dataclass(slots=True)
class TeammateInfo:
    name: str
    agent_type: str
    model: str | None
    permission_mode: PermissionMode
    status: TeammateStatus = "working"
    wake_count: int = 0
    total_iterations: int = 0
    usage: TokenUsage = field(default_factory=TokenUsage)
    worktree_name: str | None = None
    worktree_path: str | None = None
    worktree_branch: str | None = None
    last_summary: str = ""


@dataclass(frozen=True, slots=True)
class TeamTask:
    id: str
    title: str
    description: str
    status: TeamTaskStatus
    owner: str | None
    blocked_by: tuple[str, ...]
    result_summary: str
    created_at_ms: int
    updated_at_ms: int


@dataclass(frozen=True, slots=True)
class TeamMessage:
    id: str
    sender: str
    recipient: str
    content: str
    created_at_ms: int
    kind: MessageKind = "message"


@dataclass(frozen=True, slots=True)
class TeammateSpawnSpec:
    team_name: str
    member_name: str
    agent_type: str
    system_prompt: str
    allowed_tool_names: frozenset[str] | None
    extra_tools: tuple[Tool, ...]
    reminder_provider: ReminderProvider
    permission_mode: PermissionMode
    model_override: str | None
    max_turns_per_wake: int
    cwd: Path
    worktree_read_only_roots: tuple[Path, ...]
    enable_hooks: bool = True


@dataclass(frozen=True, slots=True)
class TeamWaitResult:
    messages: tuple[TeamMessage, ...]
    timed_out: bool
    working_members: tuple[str, ...]
    idle_members: tuple[str, ...]
    task_summary: str
    preserved_worktrees: tuple[tuple[str, str, str], ...]
