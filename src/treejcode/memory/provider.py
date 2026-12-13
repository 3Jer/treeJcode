"""Immutable session prefix, refreshed only at explicit lifecycle boundaries."""

from datetime import UTC, datetime

from treejcode.core.prompt import PromptContext, ReminderItem
from treejcode.memory.instructions import load_instructions
from treejcode.memory.store import MemoryStore


class MemoryPromptProvider:
    def __init__(self, store: MemoryStore) -> None:
        self.store = store
        self._snapshot: tuple[ReminderItem, ...] = ()
        self._stale: tuple[ReminderItem, ...] = ()

    async def refresh(self) -> None:
        store = self.store
        loaded = await load_instructions(store.cwd, store.security_config, store.config)
        items = []
        if loaded.text:
            items.append(ReminderItem(loaded.text, "prefix", "instructions"))
        if (
            store.config.auto_memory_enabled
            and (index := await store.load_index_for_prompt()).strip()
        ):
            directory = store.security_config.project_config_dir_name
            items.append(
                ReminderItem(
                    f"Use ReadFile for details at {directory}/memory/<filename>.\n{index}",
                    "prefix",
                    "memory",
                )
            )
        self._snapshot = tuple(items)

    def clear_stale_session_notice(self) -> None:
        self._stale = ()

    def set_stale_session_notice(self, *, last_active_ms: int, elapsed_hours: float) -> None:
        date = datetime.fromtimestamp(last_active_ms / 1000, UTC).isoformat()
        self._stale = (
            ReminderItem(
                f"Session last active {date} ({elapsed_hours:.1f} hours ago). "
                "Re-read relevant workspace files with ReadFile to check stale assumptions.",
                "prefix",
                "stale_session",
            ),
        )

    def get_reminders(self, context: PromptContext) -> tuple[ReminderItem, ...]:
        return self._stale + self._snapshot
