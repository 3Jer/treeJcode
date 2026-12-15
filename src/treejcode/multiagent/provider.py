"""Stable agent catalog and one-shot completion notices."""

from collections.abc import Callable
from html import escape

from treejcode.config import SubAgentConfig
from treejcode.core.prompt import PromptContext, ReminderItem

from .models import AgentDefinition, TaskNotification


def format_task_notification(notification: TaskNotification) -> str:
    fields = (
        ("task-id", notification.task_id),
        ("agent-type", notification.agent_type),
        ("status", notification.status),
        ("description", notification.description),
        ("summary", (notification.error or notification.summary)[:1000]),
    )
    if notification.worktree_path and notification.worktree_branch:
        fields += (
            ("worktree-path", notification.worktree_path),
            ("worktree-branch", notification.worktree_branch),
        )
    lines = [f"<{tag}>{escape(value)}</{tag}>" for tag, value in fields]
    return "\n".join(["<task-notification>", *lines, "</task-notification>"])


class SubAgentReminderProvider:
    def __init__(
        self, definitions: Callable[[], tuple[AgentDefinition, ...]], config: SubAgentConfig
    ) -> None:
        self._definitions = definitions
        self._limit = config.catalog_max_chars
        self._pending: list[ReminderItem] = []

    def get_reminders(self, context: PromptContext) -> tuple[ReminderItem, ...]:
        if "Agent" not in context.available_tools:
            return tuple(self._pending)
        lines = [
            "Available agents (Agent): omit subagent_type to fork the current "
            "conversation in the background."
        ]
        for agent in self._definitions():
            flags = (" [read-only]" if agent.read_only else "") + (
                " [background]" if agent.background else ""
            )
            lines.append(f"- {agent.name}{flags}: {agent.description}")
        return (
            ReminderItem("\n".join(lines)[: self._limit], "prefix", "subagents"),
            *self._pending,
        )

    def enqueue(self, notification: TaskNotification) -> None:
        self._pending.append(
            ReminderItem(
                format_task_notification(notification), "suffix", f"subagent:{notification.task_id}"
            )
        )

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    def drain_pending(self, count: int | None = None) -> None:
        del self._pending[:count]

    def acknowledge(self, task_id: str) -> None:
        self._pending = [item for item in self._pending if item.source != f"subagent:{task_id}"]

    def reset_session(self) -> None:
        self._pending.clear()
