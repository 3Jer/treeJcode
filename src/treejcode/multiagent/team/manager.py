from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from pathlib import Path

from treejcode.config import SecurityConfig, SubAgentConfig, TeamConfig
from treejcode.core._cancellation import Cancellation, RunCancelled, join_tasks
from treejcode.core.events import TeamEvent, TeamEventKind
from treejcode.security.models import PermissionMode
from treejcode.session.models import TokenUsage
from treejcode.tools import Tool
from treejcode.worktree import Worktree, WorktreeCleanupResult, WorktreeError, WorktreeManager
from treejcode.worktree.notice import build_worktree_notice

from ..builtins import get_builtin_agents
from ..filters import filter_teammate_tools, resolve_subagent_model
from ..manager import SubAgentManager
from ..runner import PersistentAgentRunner
from .message_bus import TeamMessageBus
from .models import (
    TeamError,
    TeamInfo,
    TeammateInfo,
    TeammateSpawnSpec,
    TeamWaitResult,
    now_ms,
    validate_member_name,
    validate_team_name,
)
from .provider import LeadTeamReminderProvider, TeammateReminderProvider
from .session import TeammateSession
from .task_board import SharedTaskBoard
from .tools import team_tools


class TeamManager:
    def __init__(
        self,
        anchor_root: Path,
        security_config: SecurityConfig,
        config: TeamConfig,
        runner: PersistentAgentRunner,
        *,
        subagent_manager: SubAgentManager | None = None,
        worktree_manager: WorktreeManager | None = None,
        on_event: Callable[[TeamEvent], None] | None = None,
        on_usage: Callable[[TokenUsage], None] | None = None,
        on_active_changed: Callable[[bool], None] | None = None,
    ) -> None:
        self.anchor = anchor_root
        self._directory = (
            anchor_root / security_config.project_config_dir_name / config.teams_dir_name
        )
        self.config = config
        self.runner = runner
        self.catalog = subagent_manager
        self.worktrees = worktree_manager
        self.on_event = on_event
        self.on_usage = on_usage
        self.on_active_changed = on_active_changed
        self.info: TeamInfo | None = None
        self._sessions: dict[str, TeammateSession] = {}
        self._preserved: list[tuple[str, str, str]] = []
        self._lock = asyncio.Lock()
        self._retiring: set[asyncio.Task[str]] = set()
        self.bus = TeamMessageBus(None)
        self.board = SharedTaskBoard(None)
        self.lead_reminder_provider = LeadTeamReminderProvider(
            lambda: self.bus if self.info else None, self._prefix
        )

    @property
    def members(self) -> tuple[TeammateInfo, ...]:
        return tuple(s.info for s in self._sessions.values())

    @property
    def working_count(self) -> int:
        return sum(m.status == "working" for m in self.members)

    def _progress(self) -> str:
        done, total = self.board.counts()
        return f"Tasks {done}/{total}"

    def _prefix(self) -> str:
        roster = ", ".join(f"{m.name} ({m.status})" for m in self.members)
        return (
            f"Team {self.info.name}: {roster}. {self._progress()}. Delegate parallel work. "
            "Coordinate with TaskList, SendMessage and TeamWait. "
            "Integrate worktrees before TeamDelete."
        )

    def emit(self, kind: TeamEventKind, member_name: str = "", message: str = "") -> None:
        self.bus.lead_event.set()
        if self.on_event and self.info:
            done, total = self.board.counts()
            event = TeamEvent(
                team_name=self.info.name,
                kind=kind,
                member_name=member_name,
                message=message,
                working_count=self.working_count,
                idle_count=len(self.members) - self.working_count,
                tasks_done=done,
                tasks_total=total,
            )
            try:
                self.on_event(event)
            except Exception:
                logging.getLogger(__name__).exception("Team event listener failed")

    def _owner_active(self, name: str) -> bool:
        return name == "lead" or (name in self._sessions and self._sessions[name].active)

    def require_team(self) -> TeamInfo:
        if not self.info:
            raise TeamError("No active team")
        return self.info

    async def create_team(self, name: str, description: str = "") -> TeamInfo:
        async with self._lock:
            if self.info or not self.config.enabled:
                raise TeamError("Team already active or disabled")
            name = validate_team_name(name)
            root = self._directory / name
            board = SharedTaskBoard(
                root / "tasks.json",
                max_tasks=self.config.max_tasks,
                anchor=self.anchor,
                owner_active=self._owner_active,
            )
            await board.initialize()
            self.board = board
            self.bus = TeamMessageBus(
                root / "events.jsonl",
                max_message_chars=self.config.max_message_chars,
                anchor=self.anchor,
            )
            self.info = TeamInfo(name, description, now_ms(), root)
            self._preserved.clear()
            if self.on_active_changed:
                self.on_active_changed(True)
            self.emit("team_created")
            return self.info

    async def spawn(
        self,
        name: str,
        prompt: str,
        *,
        subagent_type: str | None = None,
        model: str | None = None,
        isolation: str | None = None,
        max_turns: int | None = None,
        permission_mode: PermissionMode | None = None,
        parent_mode: PermissionMode = "default",
        parent_tools: Sequence[Tool] = (),
        parent_cwd: Path | None = None,
    ) -> TeammateInfo:
        async with self._lock:
            team = self.require_team()
            name = validate_member_name(name)
            if name in self._sessions:
                raise TeamError(f"Duplicate teammate: {name}")
            if len(self.members) >= self.config.max_teammates:
                raise TeamError("Teammate limit reached")
            if not prompt.strip() or permission_mode not in (None, "plan", "dontAsk"):
                raise TeamError("Non-empty prompt and dontAsk or plan permission mode required")
            if isolation not in (None, "worktree"):
                raise TeamError("Unknown isolation")
            if max_turns is not None and (type(max_turns) is not int or max_turns < 1):
                raise TeamError("Invalid max_turns")
            kind = subagent_type or "general-purpose"
            if self.catalog:
                await self.catalog.initialize()
                agent = self.catalog.get_definition(kind)
                config = self.catalog.config
            else:
                agent = next(
                    (a for a in get_builtin_agents() if a.name.lower() == kind.lower()), None
                )
                config = SubAgentConfig()
            if not agent:
                raise TeamError(f"Unknown subagent type: {kind}")
            mode = (
                "plan"
                if agent.read_only
                or "plan" in (permission_mode, parent_mode, agent.permission_mode)
                else "dontAsk"
            )
            if isolation and mode == "plan":
                raise TeamError("Worktree isolation is not allowed in plan mode")
            allowed = filter_teammate_tools(parent_tools, agent, effective_mode=mode)
            override = resolve_subagent_model(model or agent.model, config=config)
            turns = (
                max_turns
                or (agent.max_turns if subagent_type else None)
                or self.config.default_max_turns_per_wake
            )
            info = TeammateInfo(name, agent.name, override, mode)
            cwd = parent_cwd or self.anchor
            wt = None
            if isolation:
                if not self.worktrees:
                    raise TeamError("Worktree unavailable")
                try:
                    allocation = asyncio.create_task(
                        self.worktrees.create_team_worktree(team.name, name)
                    )
                    try:
                        await join_tasks(allocation)
                    except asyncio.CancelledError:
                        if not allocation.cancelled() and not allocation.exception():
                            cleanup = asyncio.create_task(self._cleanup(name, allocation.result()))
                            await join_tasks(cleanup)
                        raise
                    wt = allocation.result()
                except WorktreeError as exc:
                    raise TeamError(str(exc)) from exc
                info.worktree_name, info.worktree_path, info.worktree_branch = (
                    wt.name,
                    str(wt.path),
                    wt.branch,
                )
                prompt = build_worktree_notice(cwd, wt.path, wt.branch) + "\n" + prompt
            spec = TeammateSpawnSpec(
                team.name,
                name,
                agent.name,
                agent.system_prompt,
                allowed,
                team_tools(self, name),
                TeammateReminderProvider(team.name, name, self.bus),
                mode,
                override,
                min(turns, self.config.max_turns_per_wake_limit),
                wt.path if wt else cwd,
                wt.symlinked_targets if wt else (),
            )
            try:
                child = self.runner.create_teammate_session(spec)
            except BaseException:
                await self._cleanup(name, wt)
                raise
            session = TeammateSession(self, info, child, wt)
            self._sessions[name] = session
            session.start(prompt)
            self.emit("member_spawned", name)
            return info

    async def send_message(self, sender: str, to: str, message: str) -> None:
        self.require_team()
        if sender == "lead" or to != "*":
            for name, session in self._sessions.items():
                if (
                    to in (name, "*")
                    and session.info.wake_count >= self.config.max_wakes_per_teammate
                ):
                    await session.report_limit()
                    raise TeamError(f"{name} reached wake limit. Review or TeamStop.")
        bus = self.bus
        if to != "*" and not self._owner_active(to):
            raise TeamError(f"Unknown or stopped teammate: {to}")
        messages = bus.deliver(sender, to, message)
        for item in messages:
            if item.recipient == "lead":
                self.emit("message_for_lead", sender, message[:200])
            else:
                member = self._sessions[item.recipient].info
                if member.status == "idle":
                    member.status = "working"
                    self.emit("member_working", member.name)
        await bus.audit(messages)

    async def wait(
        self,
        *,
        timeout_seconds: float | None = None,
        target: str | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> TeamWaitResult:
        self.require_team()
        if (
            target is not None
            and target not in self._sessions
            and not any(msg.sender == target for msg in self.bus.peek_unread("lead"))
        ):
            raise TeamError(f"Unknown teammate: {target}")
        if timeout_seconds is not None and not 0.1 <= timeout_seconds <= 300:
            raise TeamError("Invalid timeout")
        bus = self.bus

        def working() -> tuple[str, ...]:
            return tuple(
                m.name
                for m in self.members
                if m.status == "working" and (not target or m.name == target)
            )

        initial = working()
        timed_out = False
        try:
            async with (
                Cancellation(cancel_event) as cancellation,
                asyncio.timeout(timeout_seconds or self.config.default_wait_timeout_seconds),
            ):
                while True:
                    cancellation.check()
                    bus.lead_event.clear()
                    if any(not target or m.sender == target for m in bus.peek_unread("lead")):
                        break
                    if not initial or working() != initial:
                        break
                    await cancellation.wait(bus.lead_event.wait())
        except RunCancelled as exc:
            raise asyncio.CancelledError from exc
        except TimeoutError:
            timed_out = True
        messages = tuple(m for m in bus.peek_unread("lead") if not target or m.sender == target)
        bus.acknowledge("lead", {m.id for m in messages})
        return TeamWaitResult(
            messages,
            timed_out,
            tuple(m.name for m in self.members if m.status == "working"),
            tuple(m.name for m in self.members if m.status == "idle"),
            self._progress(),
            tuple(self._preserved),
        )

    async def _cleanup(self, name: str, wt: Worktree | None) -> str:
        if wt and self.worktrees:
            try:
                result = await self.worktrees.auto_cleanup(wt.name, base_commit=wt.base_commit)
            except (OSError, WorktreeError) as exc:
                self.worktrees.release_occupancy(wt.name)
                result = WorktreeCleanupResult(wt.name, True, wt.path, wt.branch, str(exc))
            if result.kept:
                if result.path is None and result.branch:
                    self._preserved.append((name, "", result.branch))
                    return f" Preserved worktree_branch={result.branch} ({result.reason})"
                self._preserved.append((name, str(wt.path), wt.branch))
                return (
                    f" Preserved worktree_path={wt.path} "
                    f"worktree_branch={wt.branch} ({result.reason})"
                )
        return ""

    async def retire(self, session: TeammateSession, error: str) -> str:
        name = session.info.name
        report = f"Stopped {name}."
        try:
            released = await self.board.release_owner_tasks(name)
            if released:
                report += " Released: " + ", ".join(released)
        except TeamError as exc:
            error = f"{error} {exc}"
        report += await self._cleanup(name, session.worktree)
        # Remove identity and deliver the final notice in one event-loop step.
        # The audit may outlive that identity, but never the owning team.
        bus = session.bus
        if error:
            report = f"{error}. {report}"
            messages = bus.deliver(name, "lead", report, kind="error_notice")
        bus.unregister(name)
        self._sessions.pop(name)
        self.emit("member_error" if error else "member_stopped", name, report)
        if error:
            self._retiring.add(session.task)
            try:
                await bus.audit(messages)
            finally:
                self._retiring.discard(session.task)
        return report

    async def _drain(self, sessions: Sequence[TeammateSession]) -> str:
        tasks = [asyncio.create_task(s.stop()) for s in sessions]
        await join_tasks(*tasks)
        return "\n".join(t.result() for t in tasks)

    async def stop(self, name: str) -> str:
        async with self._lock:
            if name not in self._sessions:
                raise TeamError(f"Unknown teammate: {name}")
            return await self._drain([self._sessions[name]])

    async def delete_team(self, force: bool = False) -> str:
        async with self._lock:
            team = self.require_team()
            if self.working_count and not force:
                raise TeamError("Teammates still working. Use force to disband.")
            report = await self._drain(self._sessions.values())
            await join_tasks(*self._retiring)
            self.emit("team_deleted")
            self.info = None
            self.bus = TeamMessageBus(None)
            self.board = SharedTaskBoard(None)
            if self.on_active_changed:
                self.on_active_changed(False)
            return f"Disbanded {team.name}.\n{report}".strip()

    async def aclose(self) -> None:
        if self.info:
            await self.delete_team(force=True)
