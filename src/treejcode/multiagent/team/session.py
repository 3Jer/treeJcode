"""One long-lived child loop per member. No polling while idle."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from treejcode.session.models import TokenUsage
from treejcode.worktree import Worktree

from ..runner import PersistentAgentSession
from .models import TeamError, TeammateInfo
from .provider import format_messages

if TYPE_CHECKING:
    from .manager import TeamManager


class TeammateSession:
    def __init__(
        self,
        manager: TeamManager,
        info: TeammateInfo,
        child: PersistentAgentSession,
        worktree: Worktree | None,
    ) -> None:
        self.manager = manager
        self.info = info
        self.child = child
        self.worktree = worktree
        self.cancel = asyncio.Event()
        self.bus = manager.bus
        self.wake = self.bus.register(info.name)
        self.limit_reported = False
        self._closing = False
        self.task: asyncio.Task[str]

    @property
    def active(self) -> bool:
        return not self._closing and not self.cancel.is_set()

    def start(self, prompt: str) -> None:
        self.task = asyncio.create_task(self._loop(prompt), name=f"teammate:{self.info.name}")

    async def stop(self) -> str:
        self.cancel.set()
        self.wake.set()
        done, _ = await asyncio.wait([self.task], timeout=self.manager.config.drain_timeout_seconds)
        if not done and not self._closing:
            self.task.cancel()
        return await self.task

    async def _execute_turn(self, prompt: str) -> None:
        before = self.child.total_usage
        try:
            outcome = await self.child.run_turn(prompt, cancel_event=self.cancel)
        finally:
            after = self.child.total_usage
            delta = TokenUsage(**{k: v - getattr(before, k) for k, v in after.model_dump().items()})
            self.info.usage = after
            if self.manager.on_usage:
                self.manager.on_usage(delta)
        self.info.total_iterations += outcome.iterations
        self.info.last_summary = outcome.final_text[:500]
        if outcome.status != "completed" and not self.cancel.is_set():
            raise TeamError(outcome.error or "Teammate turn interrupted")

    async def _loop(self, prompt: str) -> str:
        error = ""
        try:
            if not self.cancel.is_set():
                await self._execute_turn(prompt)
            while not self.cancel.is_set():
                # Drain and reset the signal together. Never clear it after awaiting audit I/O.
                pending = self.bus.take_all_unread(self.info.name)
                if pending and self.info.wake_count < self.manager.config.max_wakes_per_teammate:
                    self.info.wake_count += 1
                    if self.info.status != "working":
                        self.info.status = "working"
                        self.manager.emit("member_working", self.info.name)
                    await self._execute_turn(format_messages(pending))
                    continue
                self.info.status = "idle"
                if pending:
                    await self.report_limit()
                else:
                    tasks = self.manager.board.list_tasks(owner=self.info.name)
                    summary = " ".join(f"{t.id}:{t.status}" for t in tasks)
                    notice = f"Idle: {self.info.last_summary} Tasks: {summary or 'none'}"
                    self.manager.emit("member_idle", self.info.name, notice)
                    await self.bus.send(self.info.name, "lead", notice, kind="idle_notice")
                await self.wake.wait()
        except asyncio.CancelledError:
            if not self.cancel.is_set():
                error = "Teammate cancelled unexpectedly"
        except Exception as exc:
            error = str(exc) or type(exc).__name__
        self._closing = True
        try:
            await self.child.aclose()
        except Exception as exc:
            error = f"Teammate close failed: {exc}"
        return await self.manager.retire(self, error)

    async def report_limit(self) -> None:
        if not self.limit_reported:
            self.limit_reported = True
            message = "Teammate reached max wake limit. Review or use TeamStop."
            self.manager.emit("member_error", self.info.name, message)
            await self.bus.send(self.info.name, "lead", message, kind="error_notice")
