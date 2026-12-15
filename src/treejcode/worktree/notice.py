from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from .models import WorktreeSession


@dataclass(frozen=True, slots=True)
class _Reminder:
    content: str
    placement: Literal["prefix"] = "prefix"
    source: str = "worktree"


class WorktreeReminderProvider:
    def __init__(self, session: Callable[[], WorktreeSession | None]) -> None:
        self._session = session

    def get_reminders(self, context: object) -> tuple[_Reminder, ...]:
        session = self._session()
        if not session:
            return ()
        return (
            _Reminder(
                f"Active worktree: {session.worktree_name} ({session.worktree_branch}). "
                f"Use cwd {session.worktree_path}. Original workspace: {session.original_cwd}."
            ),
        )
