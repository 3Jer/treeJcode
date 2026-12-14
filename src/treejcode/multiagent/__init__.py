"""Subagent definitions and delegation contracts."""

from .manager import SubAgentManager
from .models import (
    AgentDefinition,
    AgentDiscoveryResult,
    AgentLoadWarning,
    AgentSource,
    ForkParentSnapshot,
    QuerySource,
    SubAgentContextMode,
    SubAgentError,
    SubAgentOutcome,
    SubAgentRunRecord,
    SubAgentSpawnSpec,
    SubAgentTaskStatus,
    TaskNotification,
)
from .provider import SubAgentReminderProvider
from .runner import ChildAgentRunner, SubAgentHookRunner, run_child_loop_to_completion
from .tool import AgentTool, TaskOutputTool

__all__ = [
    "AgentTool",
    "TaskOutputTool",
    "SubAgentManager",
    "SubAgentReminderProvider",
    "ChildAgentRunner",
    "SubAgentHookRunner",
    "run_child_loop_to_completion",
    "QuerySource",
    "AgentSource",
    "SubAgentContextMode",
    "SubAgentTaskStatus",
    "SubAgentError",
    "AgentDefinition",
    "AgentLoadWarning",
    "AgentDiscoveryResult",
    "ForkParentSnapshot",
    "SubAgentSpawnSpec",
    "SubAgentOutcome",
    "SubAgentRunRecord",
    "TaskNotification",
]
