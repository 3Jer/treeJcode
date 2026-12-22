"""Events emitted by the agent, independent of terminal and provider protocols."""

from typing import Any, Literal

from pydantic import BaseModel, Field

from treejcode.session.models import TokenUsage

type FinishReason = Literal["completed", "max_tokens", "max_iterations", "cancelled", "error"]


class ThinkingDeltaAgentEvent(BaseModel):
    type: Literal["thinking_delta"] = "thinking_delta"
    delta: str
    iteration: int


class TextDeltaAgentEvent(BaseModel):
    type: Literal["text_delta"] = "text_delta"
    delta: str
    iteration: int


class ToolUseStartEvent(BaseModel):
    type: Literal["tool_use_start"] = "tool_use_start"
    tool_use_id: str
    name: str
    input: dict[str, Any]
    iteration: int


class ToolResultEvent(BaseModel):
    type: Literal["tool_result"] = "tool_result"
    tool_use_id: str
    name: str
    content: str
    is_error: bool
    duration_ms: int
    iteration: int
    metadata: dict[str, Any] = Field(default_factory=dict)


class PermissionRequestEvent(BaseModel):
    type: Literal["permission_request"] = "permission_request"
    request_id: str
    tool_use_id: str
    tool_name: str
    params: dict[str, Any]
    summary: str
    reason: str
    layer: str
    suggested_rule: str | None = None
    out_of_sandbox: bool = False
    iteration: int


class UsageAgentEvent(BaseModel):
    type: Literal["usage"] = "usage"
    turn_usage: TokenUsage
    total_usage: TokenUsage
    iteration: int


class TurnCompleteEvent(BaseModel):
    type: Literal["turn_complete"] = "turn_complete"
    iteration: int
    stop_reason: str | None
    has_tool_use: bool
    text: str


class AgentErrorEvent(BaseModel):
    type: Literal["error"] = "error"
    message: str
    status_code: int | None = None
    iteration: int = 0


class LoopCompleteEvent(BaseModel):
    type: Literal["loop_complete"] = "loop_complete"
    finish_reason: FinishReason
    iterations: int
    final_text: str
    total_usage: TokenUsage


type CompactionTrigger = Literal["auto", "force", "emergency", "manual"]
type CompactionStrategy = Literal["llm_summary", "deterministic_trim"]


class CompactionStartEvent(BaseModel):
    type: Literal["compaction_start"] = "compaction_start"
    trigger: CompactionTrigger
    tokens_before: int
    context_window: int
    iteration: int = 0


class CompactionCompleteEvent(BaseModel):
    usage: TokenUsage | None = None
    type: Literal["compaction_complete"] = "compaction_complete"
    trigger: CompactionTrigger
    strategy: CompactionStrategy
    tokens_before: int
    tokens_after: int
    messages_before: int
    messages_after: int
    reinjected_files: tuple[str, ...] = ()
    iteration: int = 0


class CompactionFailedEvent(BaseModel):
    usage: TokenUsage | None = None
    type: Literal["compaction_failed"] = "compaction_failed"
    trigger: CompactionTrigger
    reason: str
    consecutive_failures: int
    circuit_open: bool
    iteration: int = 0


class MemoryUpdatedEvent(BaseModel):
    type: Literal["memory_updated"] = "memory_updated"
    source: Literal["extraction", "consolidation"]
    added: tuple[str, ...] = ()
    updated: tuple[str, ...] = ()
    deleted: tuple[str, ...] = ()
    summary: str = ""


class SessionNoticeEvent(BaseModel):
    type: Literal["session_notice"] = "session_notice"
    level: Literal["info", "warning"] = "info"
    message: str


class HookExecutionEvent(BaseModel):
    type: Literal["hook_execution"] = "hook_execution"
    hook_id: str
    event: str
    action_type: str
    status: Literal["succeeded", "rejected", "failed", "skipped", "scheduled"]
    message: str = ""


type SubAgentEventStatus = Literal["started", "completed", "failed", "cancelled"]


class SubAgentEvent(BaseModel):
    type: Literal["subagent"] = "subagent"
    task_id: str
    agent_type: str  # Definition name or "fork"
    description: str
    background: bool
    status: SubAgentEventStatus
    iterations: int = 0
    message: str = ""


type TeamEventKind = Literal[
    "team_created",
    "team_deleted",
    "member_spawned",
    "member_working",
    "member_idle",
    "member_stopped",
    "member_error",
    "message_for_lead",
]


class TeamEvent(BaseModel):
    type: Literal["team"] = "team"
    team_name: str
    kind: TeamEventKind
    member_name: str = ""
    message: str = ""
    working_count: int = 0
    idle_count: int = 0
    tasks_done: int = 0
    tasks_total: int = 0


type AgentEvent = (
    ThinkingDeltaAgentEvent
    | TextDeltaAgentEvent
    | ToolUseStartEvent
    | ToolResultEvent
    | PermissionRequestEvent
    | UsageAgentEvent
    | TurnCompleteEvent
    | AgentErrorEvent
    | CompactionStartEvent
    | CompactionCompleteEvent
    | CompactionFailedEvent
    | MemoryUpdatedEvent
    | TeamEvent
    | SubAgentEvent
    | HookExecutionEvent
    | SessionNoticeEvent
    | LoopCompleteEvent
)
