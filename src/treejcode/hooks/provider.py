"""Session-stable and next-request reminders, never written to conversation history."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from treejcode.core.prompt.reminders import PromptContext, ReminderItem, ReminderPlacement


class HookReminderProvider:
    def __init__(self) -> None:
        self._session_prefix: list[ReminderItem] = []
        self._pending_suffix: list[ReminderItem] = []

    def add_prompt(self, content: str, *, hook_id: str, placement: ReminderPlacement) -> None:
        from treejcode.core.prompt.reminders import ReminderItem

        target = self._session_prefix if placement == "prefix" else self._pending_suffix
        target.append(ReminderItem(content, placement, f"hook:{hook_id}"))

    def get_reminders(self, context: PromptContext) -> tuple[ReminderItem, ...]:
        return (*self._session_prefix, *self._pending_suffix)

    @property
    def pending_count(self) -> int:
        return len(self._pending_suffix)

    def drain_pending_suffix(self, count: int | None = None) -> None:
        # Prompts added while streaming belong to the next request.
        del self._pending_suffix[:count]

    def reset_session(self) -> None:
        self._session_prefix.clear()
        self._pending_suffix.clear()
