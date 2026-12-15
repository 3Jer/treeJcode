from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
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


def build_worktree_notice(parent_cwd: Path, worktree_path: Path, branch: str) -> str:
    return f"""<worktree-context>
You are working in an isolated Git Worktree:
- Worktree directory (your cwd): {worktree_path}
- Worktree branch: {branch}
- Primary repository directory (parent cwd): {parent_cwd}

Rules:
1. All relative paths resolve inside your worktree directory.
2. If the task mentions absolute paths under {parent_cwd},
translate them to the corresponding path under {worktree_path} before reading or editing.
3. Re-read files inside your worktree before editing; never assume prior contents without checking.
4. Commit your changes on branch '{branch}' if appropriate for the task.
Clean worktrees with no changes or commits are automatically cleaned up on completion.
</worktree-context>"""
