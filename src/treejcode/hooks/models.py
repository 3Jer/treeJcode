from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from .variables import extract_file_path

if TYPE_CHECKING:
    from .conditions import ConditionGroup


type HookEvent = Literal[
    "startup",
    "shutdown",
    "session_start",
    "session_end",
    "turn_start",
    "turn_end",
    "pre_send",
    "post_receive",
    "pre_tool_use",
    "post_tool_use",
    "compact",
]

VALID_HOOK_EVENTS: frozenset[str] = frozenset(
    {
        "startup",
        "shutdown",
        "session_start",
        "session_end",
        "turn_start",
        "turn_end",
        "pre_send",
        "post_receive",
        "pre_tool_use",
        "post_tool_use",
        "compact",
    }
)

type HookSource = Literal["global", "project", "local"]
type HttpMethod = Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
type HookStatus = Literal["succeeded", "rejected", "failed", "skipped", "scheduled"]


@dataclass(frozen=True, slots=True)
class CommandAction:
    command: str
    timeout: float | None = None
    reject: bool = False
    reject_on_nonzero: bool = False
    type: Literal["command"] = "command"


@dataclass(frozen=True, slots=True)
class PromptAction:
    prompt: str
    reject: bool = False
    type: Literal["prompt"] = "prompt"


@dataclass(frozen=True, slots=True)
class HttpAction:
    url: str
    method: HttpMethod = "POST"
    headers: tuple[tuple[str, str], ...] = ()
    body: str | dict[str, Any] | list[Any] | None = None
    timeout: float | None = None
    reject: bool = False
    type: Literal["http"] = "http"


@dataclass(frozen=True, slots=True)
class AgentAction:
    prompt: str
    timeout: float | None = None
    reject: bool = False
    type: Literal["agent"] = "agent"


type HookAction = CommandAction | PromptAction | HttpAction | AgentAction


@dataclass(frozen=True, slots=True)
class HookDefinition:
    id: str  # Explicit YAML id or synthetic "{source}:{index}"
    event: HookEvent
    action: HookAction
    source: HookSource
    source_path: Path
    name: str | None = None  # Optional display name
    raw_condition: str | None = None
    condition: ConditionGroup | None = None  # Pre-compiled AST; None means always match
    once: bool = False
    is_async: bool = False  # Mapped from YAML key `async`
    enabled: bool = True
    explicit_id: bool = False  # True when user specified `id:` in YAML
    overridden_from: tuple[HookSource, ...] = ()


@dataclass(frozen=True, slots=True)
class HookContext:
    event: HookEvent
    cwd: Path
    session_id: str = ""
    mode: str = "default"
    iteration: int = 0
    tool_name: str = ""
    tool_args: dict[str, Any] = field(default_factory=dict)
    tool_result: str = ""
    is_error: bool = False
    message: str = ""
    error: str = ""
    file_path: str = ""  # Derived via extract_file_path(tool_name, tool_args) if not explicitly set

    def get_field(self, field_name: str) -> str:
        """Resolve DSL fields: event, tool, file_path, is_error, error, mode, args.<key>."""
        if field_name == "tool":
            return self.tool_name
        if field_name == "file_path":
            return self.file_path or extract_file_path(self.tool_name, self.tool_args)
        if field_name in ("event", "is_error", "error", "mode"):
            value = getattr(self, field_name)
        elif field_name.startswith("args."):
            value = self.tool_args
            for key in field_name.split(".")[1:]:
                if not isinstance(value, dict):
                    return ""
                value = value.get(key)
        else:
            return ""
        if isinstance(value, bool):
            return "true" if value else "false"
        return "" if value is None else str(value)


@dataclass(frozen=True, slots=True)
class HookLoadWarning:
    path: Path
    source: HookSource
    reason: str
    hook_id: str | None = None


@dataclass(frozen=True, slots=True)
class HookLoadResult:
    hooks: tuple[HookDefinition, ...]
    warnings: tuple[HookLoadWarning, ...]


@dataclass(frozen=True, slots=True)
class HookExecutionResult:
    hook_id: str
    event: HookEvent
    action_type: Literal["command", "prompt", "http", "agent"]
    status: HookStatus
    output: str = ""
    error: str = ""
    rejected: bool = False
    reject_reason: str = ""
    duration_ms: int = 0


@dataclass(frozen=True, slots=True)
class HookRejection:
    hook_id: str
    hook_name: str | None
    reason: str
