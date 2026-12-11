"""Per-request instructions that attach to existing user messages."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from treejcode.config import AgentMode

type ReminderPlacement = Literal["prefix", "suffix"]


@dataclass(frozen=True)
class ReminderItem:
    content: str
    placement: ReminderPlacement = "suffix"
    source: str = ""


@dataclass(frozen=True)
class PromptContext:
    cwd: Path
    mode: AgentMode
    plan_file: str
    iteration: int
    available_tools: tuple[str, ...] = ()


class ReminderProvider(Protocol):
    def get_reminders(self, context: PromptContext) -> Sequence[ReminderItem]: ...


_REMINDER_TAG = re.compile(r"<(/?system-reminder(?=[\s/>])[^<>]*)>", re.IGNORECASE)


def wrap_system_reminder(content: str) -> str:
    if not (text := content.strip()):
        return ""
    sanitized = _REMINDER_TAG.sub(r"&lt;\1&gt;", text)
    return f"<system-reminder>\n{sanitized}\n</system-reminder>"


class PlanModeReminderProvider:
    def get_reminders(self, context: PromptContext) -> tuple[ReminderItem, ...]:
        if context.mode != "plan":
            return ()
        return (
            ReminderItem(
                content=(
                    "Plan Mode is active. Inspect the codebase with the read-only tools ReadFile, "
                    f"Glob, and Grep. Write or update the implementation plan only in "
                    f"{context.plan_file}. Do not modify other files or run shell commands. "
                    "Report the completed plan clearly to the user."
                ),
                placement="suffix",
                source="plan_mode",
            ),
        )
