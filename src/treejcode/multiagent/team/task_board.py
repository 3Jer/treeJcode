"""A single writer publishes immutable snapshots only after durable replacement."""

import asyncio
import json
from collections.abc import Callable, Sequence
from dataclasses import asdict, replace
from pathlib import Path
from typing import get_args

from treejcode._disk import finish_io

from .models import TeamError, TeamTask, TeamTaskStatus, now_ms
from .storage import replace_snapshot


class _Unset: ...


UNSET = _Unset()


class SharedTaskBoard:
    def __init__(
        self,
        storage_path: Path | None,
        *,
        max_tasks: int = 50,
        anchor: Path | None = None,
        owner_active: Callable[[str], bool] | None = None,
    ) -> None:
        self._owner_active = owner_active
        self._path = storage_path
        self._anchor = anchor
        self._limit = max_tasks
        self._tasks: dict[str, TeamTask] = {}
        self._lock = asyncio.Lock()

    def _validate_owner(self, owner: str | None) -> None:
        if owner is not None and self._owner_active and not self._owner_active(owner):
            raise TeamError(f"Unknown or stopped owner: {owner}")

    def get_task(self, task_id: str) -> TeamTask:
        if task_id not in self._tasks:
            raise TeamError(f"Unknown task: {task_id}")
        return self._tasks[task_id]

    def list_tasks(
        self, *, status: TeamTaskStatus | None = None, owner: str | None = None
    ) -> tuple[TeamTask, ...]:
        return tuple(
            t
            for t in self._tasks.values()
            if (status is None or t.status == status) and (owner is None or t.owner == owner)
        )

    def counts(self) -> tuple[int, int]:
        return len(self.list_tasks(status="completed")), len(self._tasks)

    def _unmet(self, deps: Sequence[str]) -> list[str]:
        return [dep for dep in deps if self.get_task(dep).status != "completed"]

    def is_ready(self, task: TeamTask) -> bool:
        return task.status == "pending" and not self._unmet(task.blocked_by)

    async def _publish(self, changes: dict[str, TeamTask]) -> None:
        tasks = self._tasks | changes
        path = self._path

        if path is not None:

            def write() -> None:
                replace_snapshot(
                    path, self._anchor, json.dumps([asdict(t) for t in tasks.values()])
                )

            try:
                await finish_io(write)
            except OSError as exc:
                raise TeamError(f"Cannot persist tasks: {exc}") from exc
        self._tasks = tasks

    async def initialize(self) -> None:
        async with self._lock:
            await self._publish({})

    async def create_task(
        self,
        *,
        title: str,
        description: str = "",
        blocked_by: Sequence[str] = (),
        owner: str | None = None,
        valid_owners: frozenset[str] | None = None,
    ) -> TeamTask:
        async with self._lock:
            if len(self._tasks) >= self._limit:
                raise TeamError("Team task limit reached")
            if not title.strip():
                raise TeamError("Task title required")
            self._validate_owner(owner)
            if owner is not None and valid_owners is not None and owner not in valid_owners:
                raise TeamError(f"Unknown owner: {owner}")
            deps = tuple(dict.fromkeys(blocked_by))
            for dep in deps:
                self.get_task(dep)
            now = now_ms()
            task = TeamTask(
                f"T{len(self._tasks) + 1}",
                title.strip(),
                description,
                "pending",
                owner,
                deps,
                "",
                now,
                now,
            )
            await self._publish({task.id: task})
            return task

    def _check_cycle(self, task_id: str, deps: Sequence[str]) -> None:
        stack = list(deps)
        seen = set()
        while stack:
            dep = stack.pop()
            if dep == task_id:
                raise TeamError("Dependency cycle")
            if dep not in seen:
                seen.add(dep)
                stack.extend(self.get_task(dep).blocked_by)

    async def update_task(
        self,
        task_id: str,
        *,
        caller: str,
        status: TeamTaskStatus | None = None,
        owner: str | None | _Unset = UNSET,
        claim: bool = False,
        add_blocked_by: Sequence[str] = (),
        remove_blocked_by: Sequence[str] = (),
        result_summary: str | None = None,
    ) -> TeamTask:
        async with self._lock:
            task = self.get_task(task_id)
            if status is not None and status not in get_args(TeamTaskStatus.__value__):
                raise TeamError("Invalid status")
            self._check_cycle(task_id, add_blocked_by)
            deps = tuple(
                d
                for d in dict.fromkeys((*task.blocked_by, *add_blocked_by))
                if d not in remove_blocked_by
            )
            if claim:
                if task.owner not in (None, caller):
                    raise TeamError(f"Task already claimed by {task.owner}")
                if task.status != "pending":
                    raise TeamError("Task not pending")
                owner, status = caller, "in_progress"
            if status == "in_progress" and (unmet := self._unmet(deps)):
                raise TeamError(f"Task blocked by {', '.join(unmet)}")
            updated = replace(
                task,
                status=status or task.status,
                owner=task.owner if owner is UNSET else owner,
                blocked_by=deps,
                result_summary=task.result_summary if result_summary is None else result_summary,
                updated_at_ms=now_ms(),
            )
            if owner is not UNSET or updated.status == "in_progress":
                self._validate_owner(updated.owner)
            await self._publish({task_id: updated})
            return updated

    async def release_owner_tasks(self, owner: str) -> tuple[str, ...]:
        async with self._lock:
            changes = {
                t.id: replace(t, status="pending", owner=None, updated_at_ms=now_ms())
                for t in self.list_tasks(status="in_progress", owner=owner)
            }
            if changes:
                await self._publish(changes)
            return tuple(changes)
