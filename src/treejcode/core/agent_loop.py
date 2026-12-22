"""Run ReAct turns and preserve valid conversation history on interruption."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator, Sequence
from contextlib import aclosing, contextmanager, suppress
from dataclasses import asdict, dataclass, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from treejcode.config import (
    AgentConfig,
    AgentMode,
    CompactionConfig,
    HookConfig,
    SkillConfig,
    SubAgentConfig,
    TeamConfig,
    WorktreeConfig,
)
from treejcode.core._cancellation import Cancellation, RunCancelled, join_tasks
from treejcode.core.compaction import (
    CompactionResult,
    ContextCompactor,
    PostCompactAttachmentProvider,
)
from treejcode.core.compaction.spill import (
    enforce_turn_result_budget,
    spill_root,
    spill_single_result,
)
from treejcode.core.compaction.tokens import estimate_message_tokens
from treejcode.core.events import (
    AgentErrorEvent,
    AgentEvent,
    CompactionCompleteEvent,
    CompactionFailedEvent,
    CompactionStartEvent,
    CompactionStrategy,
    CompactionTrigger,
    FinishReason,
    HookExecutionEvent,
    LoopCompleteEvent,
    PermissionRequestEvent,
    SessionNoticeEvent,
    SubAgentEvent,
    TeamEvent,
    TextDeltaAgentEvent,
    ThinkingDeltaAgentEvent,
    TurnCompleteEvent,
    UsageAgentEvent,
)
from treejcode.core.prompt import (
    AssembledPrompt,
    EnvironmentContext,
    PlanModeReminderProvider,
    PromptContext,
    PromptPipeline,
    ReminderProvider,
    collect_environment,
)
from treejcode.core.scheduler import (
    TimedExecution,
    ToolEventQueue,
    execute_tool_batches,
    partition_tool_calls,
)
from treejcode.core.skill_execution import ForkSkillRunner, is_tool_allowed
from treejcode.core.state import TurnDecision, classify_turn, is_max_tokens_stop
from treejcode.hooks import (
    AgentHookRunner,
    HookContext,
    HookDefinition,
    HookEngine,
    HookEvent,
    HookExecutionResult,
    HookLoadResult,
    HookLoadWarning,
)
from treejcode.hooks.variables import extract_file_path
from treejcode.llm.base import (
    ErrorEvent,
    LLMClient,
    MessageDoneEvent,
    StreamEvent,
    TextDeltaEvent,
    ThinkingDeltaEvent,
    UsageEvent,
)
from treejcode.security.engine import PermissionEngine
from treejcode.security.middleware import PermissionMiddleware
from treejcode.security.models import (
    CYCLE_PERMISSION_MODES,
    ApprovalChoice,
    ApprovalHandler,
    PermissionRequest,
    PermissionRule,
    SandboxMode,
    SandboxStatus,
    SecurityConfig,
)
from treejcode.security.os_sandbox import OsSandbox
from treejcode.security.rules import PermissionConfigError, RuleStore, parse_rule
from treejcode.session import ActiveSession, RecoveredSession, SessionManager, SessionSummary
from treejcode.session.manager import ConversationManager, StreamTurnAccumulator
from treejcode.session.models import (
    ContentBlock,
    Message,
    TextBlock,
    ThinkingBlock,
    TokenUsage,
    ToolResultBlock,
    ToolUseBlock,
)
from treejcode.skills import (
    SkillDocument,
    SkillError,
    SkillLoadWarning,
    SkillManager,
    SkillMetadata,
)
from treejcode.skills.tool import LoadSkillTool
from treejcode.tools import Tool, ToolContext, ToolRegistry, ToolResult
from treejcode.tools.builtins.bash import BashTool
from treejcode.worktree import (
    ExitWorktreeAction,
    StaleCleanupReport,
    Worktree,
    WorktreeCleanupResult,
    WorktreeError,
    WorktreeManager,
    WorktreeSession,
)
from treejcode.worktree.notice import WorktreeReminderProvider

if TYPE_CHECKING:
    from treejcode.commands.registry import CommandRegistry
    from treejcode.mcp.manager import MCPManager
    from treejcode.mcp.models import MCPServerStatus
    from treejcode.memory.coordinator import MemoryCoordinator
    from treejcode.memory.store import ExtractionResult, MemoryEntry
    from treejcode.multiagent.manager import SubAgentManager
    from treejcode.multiagent.models import QuerySource, SubAgentOutcome, SubAgentSpawnSpec
    from treejcode.multiagent.runner import PersistentAgentSession
    from treejcode.multiagent.team import (
        TeamInfo,
        TeamManager,
        TeammateInfo,
        TeammateSpawnSpec,
        TeamTask,
    )
    from treejcode.multiagent.team.provider import LeadTeamReminderProvider

type _StreamItem = StreamEvent | Exception | asyncio.CancelledError | None


@dataclass(frozen=True, slots=True)
class AgentStatusSnapshot:
    mode: AgentMode
    sandbox_status: SandboxStatus
    provider: str
    model: str
    total_usage: TokenUsage
    estimated_context_tokens: int
    context_window_tokens: int
    compaction_circuit_open: bool
    registered_tools_count: int
    enabled_tools_count: int
    mcp_servers: tuple[MCPServerStatus, ...]
    message_count: int
    memory_count: int | None  # None if memory coordinator disabled
    cwd: Path
    session_id: str
    session_persisted: bool
    session_path: Path | None
    skills_count: int = 0
    hooks_count: int = 0
    agents_count: int = 0
    running_subagents_count: int = 0
    active_worktree_name: str | None = None
    active_worktree_branch: str | None = None
    worktrees_count: int = 0
    active_team_name: str | None = None
    team_working_count: int = 0
    team_idle_count: int = 0
    team_tasks_done: int = 0
    team_tasks_total: int = 0

    @property
    def team_summary(self) -> str:
        if not self.active_team_name:
            return ""
        return (
            f"Team: {self.active_team_name} ({self.team_working_count}w/"
            f"{self.team_idle_count}i · T {self.team_tasks_done}/{self.team_tasks_total})"
        )


class _ResponseError(RuntimeError):
    def __init__(self, event: ErrorEvent) -> None:
        super().__init__(event.message)
        self.status_code = event.status_code
        self.error_code = event.error_code


class _EventApprovalHandler:
    def __init__(
        self,
        pending: dict[str, asyncio.Future[ApprovalChoice]],
        events: ToolEventQueue,
        iteration: int,
        cancellation: Cancellation,
    ) -> None:
        self._pending = pending
        self._events = events
        self._iteration = iteration
        self._cancellation = cancellation

    async def request_approval(self, request: PermissionRequest) -> ApprovalChoice:
        self._cancellation.check()
        future = asyncio.get_running_loop().create_future()
        self._pending[request.request_id] = future
        try:
            self._events.put_nowait(
                PermissionRequestEvent(**asdict(request), iteration=self._iteration)
            )
            choice = await future
            self._cancellation.check()
            return choice
        except asyncio.CancelledError:
            if not asyncio.current_task().cancelling():
                # The agent closed while this task was waiting on its approval.
                raise RunCancelled from None
            raise
        finally:
            self._pending.pop(request.request_id, None)


class AgentLoop:
    def __init__(
        self,
        client: LLMClient,
        conversation: ConversationManager,
        registry: ToolRegistry,
        tool_context: ToolContext,
        *,
        config: AgentConfig | None = None,
        base_system_prompt: str | None = None,
        os_name: str | None = None,
        environment: EnvironmentContext | None = None,
        prompt_pipeline: PromptPipeline | None = None,
        reminder_providers: Sequence[ReminderProvider] | None = None,
        security_config: SecurityConfig | None = None,
        approval_handler: ApprovalHandler | None = None,
        sandbox: OsSandbox | None = None,
        interactive_permissions: bool = False,
        mcp_manager: MCPManager | None = None,
        compaction_config: CompactionConfig | None = None,
        context_window_tokens: int = 200_000,
        attachment_providers: Sequence[PostCompactAttachmentProvider] | None = None,
        session_id: str | None = None,
        session_manager: SessionManager | None = None,
        active_session: ActiveSession | None = None,
        recovered_session: RecoveredSession | None = None,
        memory_coordinator: MemoryCoordinator | None = None,
        skill_manager: SkillManager | None = None,
        skill_config: SkillConfig | None = None,
        enable_skills: bool = True,
        hook_config: HookConfig | None = None,
        hook_engine: HookEngine | None = None,
        agent_hook_runner: AgentHookRunner | None = None,
        enable_hooks: bool = True,
        subagent_config: SubAgentConfig | None = None,
        subagent_manager: SubAgentManager | None = None,
        enable_subagents: bool = True,
        enable_teams: bool = True,
        team_config: TeamConfig | None = None,
        team_manager: TeamManager | None = None,
        anchor_root: Path | None = None,
        worktree_config: WorktreeConfig | None = None,
        worktree_manager: WorktreeManager | None = None,
        enable_worktree: bool = True,
        query_source: QuerySource = "main",
        subagent_depth: int = 0,
        verbatim_system_prompt: str | None = None,
        fixed_tool_schemas: tuple[dict[str, Any], ...] | None = None,
        model_override: str | None = None,
        static_allowed_tools: frozenset[str] | None = None,
        read_only_roots: Callable[[], Sequence[Path]] | Sequence[Path] = (),
        on_background_event: Callable[[AgentEvent], None] | None = None,
    ) -> None:
        from treejcode.multiagent.filters import TEAM_ONLY_TOOLS
        from treejcode.multiagent.manager import SubAgentManager
        from treejcode.multiagent.runner import SubAgentHookRunner
        from treejcode.multiagent.team import TeamManager, team_tools
        from treejcode.multiagent.tool import AgentTool, TaskOutputTool

        self._parent_in_plan: Callable[[], bool] | None = None
        self._query_source = query_source
        self._excluded_team_tools = TEAM_ONLY_TOOLS
        self._subagent_depth = subagent_depth
        self._subagent_config = subagent_config or SubAgentConfig()
        self._verbatim_system_prompt = verbatim_system_prompt
        self._fixed_tool_schemas = fixed_tool_schemas
        self._turn_fork_snapshot = None
        self._session_manager = session_manager
        self._active_session = active_session
        self._recovered_session = recovered_session
        self._memory = memory_coordinator
        self._initialized = False
        self._initializing = asyncio.Lock()
        self._notices: list[
            SessionNoticeEvent | HookExecutionEvent | SubAgentEvent | TeamEvent
        ] = []
        self.set_background_event_listener(on_background_event)
        self._session_id = session_id or (
            active_session.session_id if active_session else uuid4().hex[:12]
        )
        settings = (compaction_config or CompactionConfig()).model_copy()
        if settings.spill_dir is not None:
            settings.spill_dir = tool_context.cwd / settings.spill_dir
        self._compactor = ContextCompactor(
            client,
            conversation,
            cwd=tool_context.cwd,
            config=settings,
            pre_compact=self._pre_compact if enable_hooks else None,
            context_window_tokens=context_window_tokens,
            attachment_providers=attachment_providers,
            model_override=model_override,
        )
        self._estimated_tokens = self._compactor.token_tracker.estimate_current_tokens(
            conversation.messages
        )
        self._client = client
        self._conversation = conversation
        # A reused registry may hold callbacks bound to a different workspace.
        stale = {
            tool.name
            for tool in registry.list_tools(enabled_only=False)
            if isinstance(tool, (LoadSkillTool, AgentTool, TaskOutputTool))
            or tool.name in TEAM_ONLY_TOOLS
        }
        if stale:
            registry = registry.scoped(lambda name: name not in stale)
        self._registry = registry
        self._tool_context = tool_context
        self._config = config.model_copy() if config is not None else AgentConfig()
        self._pre_plan_mode: AgentMode = self.mode if self.mode != "plan" else "default"
        self._os_name = os_name
        self._environment = environment
        self._mcp_manager = mcp_manager
        if prompt_pipeline is None:
            providers: list[ReminderProvider] = [
                PlanModeReminderProvider(),
                *(reminder_providers or ()),
            ]
            if self._memory:
                providers.insert(0, self._memory.prompt_provider)
            if mcp_manager is not None:
                providers.append(mcp_manager.reminder_provider)
            prompt_pipeline = PromptPipeline(
                base_system_prompt=base_system_prompt,
                providers=providers,
            )
        elif base_system_prompt is not None or reminder_providers is not None:
            raise ValueError("prompt_pipeline cannot be combined with a base prompt or reminders.")
        self._prompt_pipeline = prompt_pipeline
        self._security_config = (
            security_config
            if security_config is not None
            else sandbox.config
            if sandbox is not None
            else SecurityConfig()
        )
        self._sandbox = sandbox if sandbox is not None else OsSandbox(self._security_config)
        from treejcode.skills.provider import SkillReminderProvider
        from treejcode.skills.tracker import ActivatedSkillTracker, SkillAttachmentProvider

        self._skill_config = skill_config or SkillConfig()
        self._skill_manager: SkillManager | None = None
        self._skill_tracker = ActivatedSkillTracker()
        self._skill_conflicts: tuple[SkillLoadWarning, ...] = ()
        self._model_override = model_override
        self._static_allowed_tools = static_allowed_tools
        self._turn_allowed_tools: frozenset[str] | None = None
        self._turn_approval: ApprovalHandler | None = None
        self._turn_cancel_event: asyncio.Event | None = None
        self._read_only_roots = read_only_roots
        if enable_skills and self._skill_config.enabled:
            manager = skill_manager or SkillManager(
                tool_context.cwd, self._security_config, self._skill_config
            )
            self._skill_manager = manager
            self._read_only_roots = manager.read_only_roots
            self._prompt_pipeline = prompt_pipeline.with_provider(
                SkillReminderProvider(manager, self._skill_config)
            )
            self._compactor.providers += (
                SkillAttachmentProvider(manager, self._skill_tracker, self._skill_config),
            )
            if registry.get("LoadSkill") is None:
                registry.register(
                    LoadSkillTool(
                        manager, on_inline_loaded=self._activate_inline, run_fork=self._run_fork
                    )
                )
        self._worktree_manager = worktree_manager
        self._worktree_read_only_roots: tuple[Path, ...] = ()
        self._stale_cleanup_task: asyncio.Task[None] | None = None
        if enable_worktree and query_source == "main":
            self._worktree_manager = worktree_manager or WorktreeManager(
                self.cwd, self._security_config, worktree_config
            )
            self._prompt_pipeline = self._prompt_pipeline.with_provider(
                WorktreeReminderProvider(lambda: self.active_worktree_session)
            )
        self._subagent_manager = None
        self._subagent_provider = None
        if enable_subagents and self._subagent_config.enabled:
            self._subagent_manager = subagent_manager or SubAgentManager(
                self.cwd,
                self._security_config,
                self._subagent_config,
                self,
                on_event=self._on_subagent_event,
                on_usage=conversation.record_usage,
                worktree_manager=self._worktree_manager,
            )
            if registry.get("Agent") is None:
                registry.register(AgentTool(self._subagent_manager, self._delegation_context))
            if registry.get("TaskOutput") is None and query_source in ("main", "fork"):
                registry.register(
                    TaskOutputTool(self._subagent_manager, lambda: self._turn_cancel_event)
                )
            if query_source == "main":
                self._subagent_provider = self._subagent_manager.reminder_provider
                self._prompt_pipeline = self._prompt_pipeline.with_provider(self._subagent_provider)
        self._team_manager: TeamManager | None = None
        self._team_provider: LeadTeamReminderProvider | None = None
        team_config = team_config or TeamConfig()
        if query_source == "main" and enable_teams and team_config.enabled:
            team = team_manager or TeamManager(
                anchor_root or (session_manager.cwd if session_manager else self.cwd),
                self._security_config,
                team_config,
                self,
                subagent_manager=self._subagent_manager,
                worktree_manager=self._worktree_manager,
            )
            team.on_active_changed = self._sync_team_tools
            team.on_event = self._on_team_event
            team.on_usage = conversation.record_usage
            self._team_manager = team
            self._excluded_team_tools = frozenset()
            for tool in team_tools(team, "lead", self._delegation_context):
                registry.register(tool, enabled=tool.name == "TeamCreate" or team.info is not None)
            self._team_provider = team.lead_reminder_provider
            self._prompt_pipeline = self._prompt_pipeline.with_provider(self._team_provider)
        self._startup_emitted = False
        self._closed = False
        self._hook_engine = None
        self._hook_reminder_provider = None
        if enable_hooks:
            if agent_hook_runner is None and query_source != "hook_agent":
                agent_hook_runner = SubAgentHookRunner(self, self._subagent_config)
            self._hook_engine = hook_engine or HookEngine(
                self.cwd, self._security_config, hook_config, agent_runner=agent_hook_runner
            )
            if query_source == "main":
                self._hook_engine.add_execution_listener(self._on_hook_execution)
            self._hook_reminder_provider = self._hook_engine.reminder_provider
            self._prompt_pipeline = self._prompt_pipeline.with_provider(
                self._hook_reminder_provider
            )
        self._permissions: PermissionMiddleware | None = None
        self._approval_lock = asyncio.Lock()
        self._approval_handler = approval_handler
        self._interactive_permissions = interactive_permissions
        self._pending_permissions: dict[str, asyncio.Future[ApprovalChoice]] = {}
        self._running = False

    @property
    def subagent_manager(self) -> SubAgentManager | None:
        return self._subagent_manager

    @property
    def team_manager(self) -> TeamManager | None:
        return self._team_manager

    def _sync_team_tools(self, active: bool) -> None:
        from treejcode.multiagent.filters import TEAM_ONLY_TOOLS

        toggle = self._registry.enable if active else self._registry.disable
        for name in TEAM_ONLY_TOOLS - {"TeamCreate"}:
            toggle(name)

    def _on_team_event(self, event: TeamEvent) -> None:
        if self._listener and not self._running:
            self._listener(event)
        else:
            self._notices.append(event)

    def _require_team_manager(self) -> TeamManager:
        if not self._team_manager:
            raise RuntimeError("Teams are disabled.")
        return self._team_manager

    def get_team_status(self) -> tuple[TeamInfo, tuple[TeammateInfo, ...], tuple[int, int]]:
        manager = self._require_team_manager()
        return manager.require_team(), manager.members, manager.board.counts()

    def list_team_tasks(self) -> tuple[tuple[TeamTask, bool], ...]:
        manager = self._require_team_manager()
        manager.require_team()
        return tuple((t, manager.board.is_ready(t)) for t in manager.board.list_tasks())

    async def stop_teammate(self, name: str) -> str:
        return await self._require_team_manager().stop(name)

    async def disband_team(self, force: bool = False) -> str:
        return await self._require_team_manager().delete_team(force)

    def create_teammate_session(self, spec: TeammateSpawnSpec) -> PersistentAgentSession:
        from treejcode.multiagent.runner import PersistentLoopSession
        from treejcode.multiagent.team.provider import TeammateReminderProvider

        allowed = spec.allowed_tool_names
        registry = self._registry.scoped(lambda n: allowed is None or n in allowed)
        hooks = (
            self._hook_engine.fork_for_subagent()
            if spec.enable_hooks and self._hook_engine
            else None
        )
        child = AgentLoop(
            self._client,
            ConversationManager(),
            registry,
            replace(self._tool_context, cwd=spec.cwd),
            query_source="teammate",
            enable_subagents=False,
            enable_teams=False,
            enable_skills=False,
            enable_worktree=False,
            interactive_permissions=False,
            approval_handler=None,
            enable_hooks=hooks is not None,
            hook_engine=hooks,
            config=self._config.model_copy(
                update={"mode": spec.permission_mode, "max_iterations": spec.max_turns_per_wake}
            ),
            security_config=self._security_config,
            sandbox=self._sandbox,
            environment=self._environment if spec.cwd == self.cwd else None,
            os_name=self._os_name,
            context_window_tokens=self.context_window_tokens,
            compaction_config=self._compactor.config,
            base_system_prompt=spec.system_prompt,
            model_override=spec.model_override or self._model_override,
            reminder_providers=[spec.reminder_provider],
            read_only_roots=(*self._resolve_read_only_roots(), *spec.worktree_read_only_roots)
            if spec.cwd != self.cwd
            else self._effective_read_only_roots(),
        )
        child._parent_in_plan = lambda: self.mode == "plan"
        if isinstance(spec.reminder_provider, TeammateReminderProvider):
            child._team_provider = spec.reminder_provider
        child._excluded_team_tools = child._excluded_team_tools.difference(
            t.name for t in spec.extra_tools
        )
        for tool in spec.extra_tools:
            child._registry.register(tool)
        return PersistentLoopSession(child, spec)

    def _on_subagent_event(self, event: SubAgentEvent) -> None:
        if self._listener:
            self._listener(event)
        else:
            self._notices.append(event)

    def _delegation_context(self) -> dict[str, Any]:
        return dict(
            query_source=self._query_source,
            depth=self._subagent_depth,
            parent_messages=self._conversation.messages,
            parent_tools=[
                tool for tool in self._registry.list_tools() if self._tool_allowed(tool.name)
            ],
            parent_mode=self.mode,
            parent_cwd=self.cwd,
            fork_snapshot=self._turn_fork_snapshot,
            cancel_event=self._turn_cancel_event,
        )

    async def run_spec(
        self, spec: SubAgentSpawnSpec, *, cancel_event: asyncio.Event | None = None
    ) -> SubAgentOutcome:
        from treejcode.multiagent.runner import run_child_loop_to_completion

        child = self._spawn_child_loop(spec)
        outcome = await run_child_loop_to_completion(child, spec, cancel_event=cancel_event)
        if spec.query_source == "hook_agent":
            self._conversation.record_usage(outcome.usage)
        return outcome

    def _spawn_child_loop(self, spec: SubAgentSpawnSpec) -> AgentLoop:
        mode = spec.permission_mode or self.mode
        if self.mode == "plan" and mode != "dontAsk":
            mode = "plan"
        fork = spec.context_mode == "fork"
        allowed = spec.allowed_tool_names
        registry = self._registry.scoped(lambda name: allowed is None or name in allowed)
        conversation = ConversationManager()
        if fork:
            conversation.replace_messages(spec.seeded_messages)
        hooks = (
            self._hook_engine.fork_for_subagent()
            if spec.enable_hooks and self._hook_engine
            else None
        )
        interactive = (
            not spec.background and mode != "dontAsk" and spec.query_source != "hook_agent"
        )
        handler = (self._approval_handler or self._turn_approval) if interactive else None
        child = AgentLoop(
            self._client,
            conversation,
            registry,
            replace(self._tool_context, cwd=spec.worktree_path or self.cwd),
            worktree_manager=self._worktree_manager,
            enable_worktree=False,
            config=self._config.model_copy(update={"mode": mode, "max_iterations": spec.max_turns}),
            environment=None if spec.worktree_path and not fork else self._environment,
            os_name=self._os_name,
            security_config=self._security_config,
            sandbox=self._sandbox,
            context_window_tokens=self.context_window_tokens,
            compaction_config=self._compactor.config,
            approval_handler=handler,
            interactive_permissions=interactive and handler is not None,
            enable_skills=False,
            enable_hooks=hooks is not None,
            hook_engine=hooks,
            enable_subagents=fork or bool(allowed and "Agent" in allowed),
            subagent_config=self._subagent_config,
            query_source=spec.query_source,
            subagent_depth=spec.depth,
            base_system_prompt=spec.system_prompt,
            verbatim_system_prompt=spec.system_prompt if fork else None,
            fixed_tool_schemas=spec.fork_snapshot.tools if spec.fork_snapshot else None,
            model_override=spec.model_override or self._model_override,
            static_allowed_tools=(
                frozenset(t["name"] for t in spec.fork_snapshot.tools)
                if spec.fork_snapshot
                else allowed
            ),
            read_only_roots=(*self._resolve_read_only_roots(), *spec.worktree_read_only_roots)
            if spec.worktree_path
            else self._effective_read_only_roots(),
            on_background_event=self._on_subagent_event,
        )
        if interactive:
            # The parent TUI can display only one active approval at a time.
            child._approval_lock = self._approval_lock
            child._pending_permissions = self._pending_permissions
        return child

    @property
    def hook_engine(self) -> HookEngine | None:
        return self._hook_engine

    def list_hooks(self) -> tuple[HookDefinition, ...]:
        return self._hook_engine.hooks if self._hook_engine else ()

    def hook_warnings(self) -> tuple[HookLoadWarning, ...]:
        return self._hook_engine.warnings if self._hook_engine else ()

    async def reload_hooks(self) -> HookLoadResult:
        with self._exclusive_operation():
            if self._hook_engine is None:
                return HookLoadResult((), ())
            return await self._hook_engine.reload()

    def _on_hook_execution(self, result: HookExecutionResult) -> None:
        if result.status not in ("failed", "rejected", "skipped"):
            return
        notice = HookExecutionEvent(
            hook_id=result.hook_id,
            event=result.event,
            action_type=result.action_type,
            status=result.status,
            message=result.reject_reason or result.error,
        )
        if self._listener:
            self._listener(notice)
        else:
            self._notices.append(notice)

    def _hook_context(self, event: HookEvent, **values: Any) -> HookContext:
        return HookContext(event, self.cwd, self.session_id, self.mode, **values)

    async def _fire(self, event: HookEvent, **values: Any) -> None:
        if self._hook_engine:
            await self._hook_engine.run_hooks(event, self._hook_context(event, **values))

    async def emit_startup(self) -> None:
        async with self._initializing:
            if self._startup_emitted or not self._hook_engine:
                return
            await self._hook_engine.initialize()
            self._startup_emitted = True
            await self._fire("startup")

    async def _pre_compact(self, trigger: CompactionTrigger) -> None:
        if self._hook_engine:
            await self._hook_engine.initialize()
            await self._fire("compact", message=trigger)

    async def _close_team(self) -> None:
        if self._team_manager:
            await self._team_manager.aclose()
            self._notices = [n for n in self._notices if not isinstance(n, TeamEvent)]

    async def _end_session(self) -> None:
        await self._close_team()
        if self._subagent_manager:
            await self._subagent_manager.cancel_all()
            self._notices = [n for n in self._notices if not isinstance(n, SubAgentEvent)]
        if self._hook_engine:
            await self._hook_engine.initialize()
            if self._initialized:
                await self._fire("session_end")
            await self._hook_engine.cancel_agent_tasks()
            self._hook_engine.reset_session_state()
        if self.active_worktree_session:
            await self._leave_worktree()

    @property
    def skill_manager(self) -> SkillManager | None:
        return self._skill_manager

    def list_skills(self) -> tuple[SkillMetadata, ...]:
        return self._skill_manager.list_skills() if self._skill_manager else ()

    def skill_warnings(self) -> tuple[SkillLoadWarning, ...]:
        if not self._skill_manager:
            return ()
        return self._skill_manager.warnings() + self._skill_conflicts

    async def load_skill_document(self, name: str) -> SkillDocument:
        if self._skill_manager is None:
            raise SkillError("Skills are disabled.")
        return await self._skill_manager.load_document(name)

    async def init_skills(
        self, registry: CommandRegistry | None = None
    ) -> tuple[SkillMetadata, ...]:
        from treejcode.skills.commands import sync_skill_commands

        if self._skill_manager:
            await self._skill_manager.initialize()
            if registry is not None:
                self._skill_conflicts = sync_skill_commands(registry, self._skill_manager)
        return self.list_skills()

    async def reload_skills(
        self, registry: CommandRegistry | None = None
    ) -> tuple[tuple[SkillMetadata, ...], tuple[SkillLoadWarning, ...]]:
        with self._exclusive_operation():
            if self._skill_manager:
                await self._skill_manager.reload()
                self._skill_conflicts = ()
            return await self.init_skills(registry), self.skill_warnings()

    def _tool_allowed(self, name: str) -> bool:
        if self._query_source == "teammate" and self.mode == "plan":
            tool = self._registry.get(name)
            if tool is None or tool.category != "read":
                return False
        if name in self._excluded_team_tools:
            return False
        if name in ("Agent", "TaskOutput") and self._subagent_manager is None:
            return False
        if name == "LoadSkill" and self._skill_manager is None:
            return False
        return is_tool_allowed(name, self._static_allowed_tools) and is_tool_allowed(
            name, self._turn_allowed_tools
        )

    def _activate_inline(self, doc: SkillDocument) -> None:
        self._skill_tracker.record(doc.metadata.name)
        if doc.metadata.allowed_tools is None:
            return
        allowed = frozenset(doc.metadata.allowed_tools)
        if self._turn_allowed_tools is not None:
            # Intersect actual names, since two glob patterns may overlap.
            allowed = frozenset(
                t.name
                for t in self._registry.list_tools(enabled_only=False)
                if self._tool_allowed(t.name) and is_tool_allowed(t.name, allowed)
            )
        self._turn_allowed_tools = allowed

    def _fork_runner(
        self, doc: SkillDocument, args: str, *, handler: ApprovalHandler | None
    ) -> ForkSkillRunner:
        assert self._skill_manager is not None
        meta = doc.metadata
        allowed = frozenset(meta.allowed_tools) if meta.allowed_tools is not None else None
        registry = self._registry.scoped(
            lambda name: (
                name != "LoadSkill" and self._tool_allowed(name) and is_tool_allowed(name, allowed)
            )
        )
        limit = min(self._config.max_iterations, self._skill_config.fork_max_iterations)
        child = AgentLoop(
            self._client,
            ConversationManager(),
            registry,
            self._tool_context,
            config=self._config.model_copy(update={"max_iterations": limit}),
            security_config=self._security_config,
            sandbox=self._sandbox,
            environment=self._environment,
            os_name=self._os_name,
            approval_handler=self._approval_handler or handler,
            interactive_permissions=self._interactive_permissions,
            context_window_tokens=self.context_window_tokens,
            compaction_config=self._compactor.config,
            enable_skills=False,
            enable_subagents=False,
            enable_teams=False,
            enable_hooks=False,
            model_override=meta.model,
            static_allowed_tools=allowed,
            read_only_roots=self._effective_read_only_roots(),
            enable_worktree=False,
        )
        # Explicit forks emit approval events on the child stream. Responses arrive
        # through the parent, while implicit forks already use the parent's handler.
        child._pending_permissions = self._pending_permissions
        return ForkSkillRunner(child, meta.name, self._skill_manager.format_skill_prompt(doc, args))

    async def _run_fork(self, doc: SkillDocument, args: str) -> ToolResult:
        runner = self._fork_runner(doc, args, handler=self._turn_approval)
        try:
            return await runner.result(self._turn_cancel_event)
        finally:
            self._conversation.record_usage(runner.child.conversation.total_usage)

    async def run_skill(
        self,
        skill_name: str,
        args: str = "",
        *,
        display_text: str | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> AsyncGenerator[AgentEvent, None]:
        self._require_idle()
        try:
            async with Cancellation(cancel_event) as cancellation:
                cancellation.check()
                doc = await cancellation.wait(self.load_skill_document(skill_name))
        except RunCancelled:
            yield self._complete("cancelled", 0)
            return
        assert self._skill_manager is not None
        if doc.metadata.mode == "inline":
            prompt = self._skill_manager.format_skill_prompt(doc, args)
            async with aclosing(
                self.run(prompt, cancel_event=cancel_event, initial_inline_skill=doc)
            ) as events:
                async for event in events:
                    yield event
            return
        with self._exclusive_operation():
            try:
                async with Cancellation(cancel_event) as cancellation:
                    for event in await cancellation.wait(self.initialize_session()):
                        yield event
                    self._conversation.validate_user_turn()
                    await cancellation.wait(self.init_mcp())
            except RunCancelled:
                yield self._complete("cancelled", 0)
                return
            runner = self._fork_runner(doc, args, handler=None)
            async with aclosing(runner.events(cancel_event)) as events:
                async for event in events:
                    if not isinstance(event, LoopCompleteEvent):
                        yield event
                        continue
                    if event.finish_reason != "cancelled" and (
                        event.finish_reason != "error" or event.final_text
                    ):
                        user = display_text or f"/{skill_name} {args}".strip()
                        text = event.final_text or "[Skill completed with no text output]"
                        await self._commit_fork(user, text, event.total_usage)
                    else:
                        self._conversation.record_usage(event.total_usage)
                    for notice in self._take_notices():
                        yield notice
                    yield self._complete(event.finish_reason, event.iterations, event.final_text)

    async def _commit_fork(self, user: str, text: str, usage: TokenUsage) -> None:
        # Finish the compact pair even if the caller closes during a WAL append.
        async def commit() -> None:
            if self._active_session:
                await self._guard_io(self._active_session.append_message(Message.user_text(user)))
            self._conversation.begin_user_turn(user)
            await self._commit_assistant([TextBlock(text=text)], usage)
            self._estimated_tokens = self._compactor.token_tracker.estimate_current_tokens(
                self._conversation.messages
            )

        task = asyncio.create_task(commit())
        await join_tasks(task)
        task.result()

    @property
    def provider_name(self) -> str:
        return self._client.provider_name

    @property
    def model_name(self) -> str:
        return self._client.model_name

    @property
    def conversation(self) -> ConversationManager:
        return self._conversation

    @property
    def config(self) -> AgentConfig:
        return self._config.model_copy()

    @property
    def mode(self) -> AgentMode:
        if self._parent_in_plan and self._parent_in_plan():
            return "plan"
        return self._config.mode

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def context_window_tokens(self) -> int:
        return self._compactor.thresholds.context_window

    @property
    def estimated_context_tokens(self) -> int:
        return self._estimated_tokens

    @property
    def compaction_circuit_open(self) -> bool:
        return self._compactor.circuit_open

    @property
    def cwd(self) -> Path:
        return self._tool_context.cwd

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def session_persistence_enabled(self) -> bool:
        return self._session_manager is not None

    @property
    def memory_enabled(self) -> bool:
        return self._memory is not None

    @property
    def auto_memory_enabled(self) -> bool:
        return (
            self._memory is not None
            and self._memory.prompt_provider.store.config.auto_memory_enabled
        )

    @property
    def plan_file(self) -> str:
        return self._config.plan_file

    @property
    def active_worktree_session(self) -> WorktreeSession | None:
        return self._worktree_manager.current_session if self._worktree_manager else None

    def _require_worktrees(self) -> WorktreeManager:
        if not self._worktree_manager or self._query_source != "main":
            raise WorktreeError("Worktree management is disabled.")
        return self._worktree_manager

    def _resolve_read_only_roots(self) -> tuple[Path, ...]:
        roots = self._read_only_roots
        return tuple(roots() if callable(roots) else roots)

    def _effective_read_only_roots(self) -> tuple[Path, ...]:
        return (*self._resolve_read_only_roots(), *self._worktree_read_only_roots)

    def _apply_workspace_cwd(
        self, new_cwd: Path, *, worktree_read_only_roots: tuple[Path, ...] = ()
    ) -> None:
        self._tool_context = replace(self._tool_context, cwd=new_cwd)
        self._worktree_read_only_roots = worktree_read_only_roots
        self._permissions = None
        self._environment = None
        self._compactor.cwd = new_cwd
        self._compactor.file_tracker.clear()

    async def create_worktree(self, name: str, *, base_ref: str = "HEAD") -> Worktree:
        with self._exclusive_operation():
            return await self._require_worktrees().create_worktree(name, base_ref=base_ref)

    async def enter_worktree(self, name: str) -> Worktree:
        with self._exclusive_operation():
            wt, _ = await self._require_worktrees().enter_worktree(
                name, session_id=self.session_id, original_cwd=self.cwd
            )
            self._apply_workspace_cwd(wt.path, worktree_read_only_roots=wt.symlinked_targets)
            return wt

    async def _leave_worktree(
        self, action: ExitWorktreeAction = "keep", discard_changes: bool = False
    ) -> WorktreeCleanupResult:
        active = self.active_worktree_session
        try:
            _, result = await self._require_worktrees().exit_worktree(
                action=action, discard_changes=discard_changes
            )
            return result
        finally:
            # Branch cleanup can fail after Git has already removed the directory.
            if active and not self.active_worktree_session:
                self._apply_workspace_cwd(Path(active.original_cwd))

    async def exit_worktree(
        self, *, action: ExitWorktreeAction = "keep", discard_changes: bool = False
    ) -> WorktreeCleanupResult:
        with self._exclusive_operation():
            return await self._leave_worktree(action, discard_changes)

    async def remove_worktree(
        self, name: str, *, discard_changes: bool = False
    ) -> WorktreeCleanupResult:
        with self._exclusive_operation():
            return await self._require_worktrees().remove_worktree(
                name, discard_changes=discard_changes
            )

    async def list_worktrees(self) -> tuple[Worktree, ...]:
        with self._exclusive_operation():
            return await self._require_worktrees().list_worktrees()

    async def cleanup_stale_worktrees(self) -> StaleCleanupReport:
        with self._exclusive_operation():
            return await self._require_worktrees().cleanup_stale_worktrees()

    async def _cleanup_on_start(self) -> None:
        cwd = self.cwd
        with suppress(WorktreeError, OSError):
            if await asyncio.to_thread(
                lambda: any(
                    (p / ".git").is_file() or (p / ".git" / "HEAD").is_file()
                    for p in (cwd, *cwd.parents)
                )
            ):
                await self._require_worktrees().cleanup_stale_worktrees()

    async def _restore_workspace(self) -> None:
        try:
            wt, notice = await self._require_worktrees().restore_session_worktree(self.session_id)
        except (WorktreeError, OSError) as exc:
            wt, notice = None, str(exc)
        if wt:
            self._apply_workspace_cwd(wt.path, worktree_read_only_roots=wt.symlinked_targets)
        if notice:
            self._notices.append(
                SessionNoticeEvent(level="info" if wt else "warning", message=notice)
            )

    async def get_status_snapshot(self) -> AgentStatusSnapshot:
        memory_count = None
        if self.memory_enabled:
            with suppress(OSError):
                memory_count = len(await self.list_memories())
        return self.live_status_snapshot(memory_count)

    def live_status_snapshot(self, memory_count: int | None = None) -> AgentStatusSnapshot:
        """Read in-memory state for the TUI without scanning memory files."""
        current = self.active_worktree_session
        team = self._team_manager
        done, total = team.board.counts() if team else (0, 0)
        return AgentStatusSnapshot(
            active_team_name=team.info.name if team and team.info else None,
            team_working_count=team.working_count if team else 0,
            team_idle_count=len(team.members) - team.working_count if team else 0,
            team_tasks_done=done,
            team_tasks_total=total,
            active_worktree_name=current.worktree_name if current else None,
            active_worktree_branch=current.worktree_branch if current else None,
            worktrees_count=self._worktree_manager.count if self._worktree_manager else 0,
            mode=self.mode,
            sandbox_status=self.sandbox_status,
            provider=self.provider_name,
            model=self.model_name,
            total_usage=self.conversation.total_usage,
            estimated_context_tokens=self.estimated_context_tokens,
            context_window_tokens=self.context_window_tokens,
            compaction_circuit_open=self.compaction_circuit_open,
            skills_count=len(self.list_skills()),
            hooks_count=len(self.list_hooks()),
            agents_count=len(self._subagent_manager.list_definitions())
            if self._subagent_manager
            else 0,
            running_subagents_count=self._subagent_manager.running_count
            if self._subagent_manager
            else 0,
            registered_tools_count=len(self._registry.list_tools(enabled_only=False)),
            enabled_tools_count=len(self._registry.list_tools()),
            mcp_servers=self._mcp_manager.statuses if self._mcp_manager else (),
            message_count=len(self.conversation.messages),
            memory_count=memory_count,
            cwd=self.cwd,
            session_id=self.session_id,
            session_persisted=self._active_session is not None,
            session_path=self._active_session.path if self._active_session else None,
        )

    def _require_memory(self) -> MemoryCoordinator:
        if self._memory is None:
            raise RuntimeError("Memory system is disabled.")
        return self._memory

    async def list_memories(self) -> list[MemoryEntry]:
        return await asyncio.to_thread(self._require_memory().prompt_provider.store.entries)

    async def read_memory(self, filename: str) -> MemoryEntry | None:
        return await self._require_memory().prompt_provider.store.read(filename)

    async def upsert_memory(
        self, entry: MemoryEntry, *, create_only: bool = False
    ) -> ExtractionResult:
        memory = self._require_memory()
        result = await memory.prompt_provider.store.upsert(entry, create_only=create_only)
        await memory.refresh_prompt_snapshot()
        return result

    async def delete_memory(self, filename: str) -> bool:
        memory = self._require_memory()
        deleted = await memory.prompt_provider.store.delete(filename)
        if deleted:
            await memory.refresh_prompt_snapshot()
        return deleted

    def set_background_event_listener(self, listener: Callable[[AgentEvent], None] | None) -> None:
        self._listener = listener
        if self._memory:
            self._memory.set_background_event_listener(listener)

    async def initialize_session(self) -> tuple[AgentEvent, ...]:
        async with self._initializing:
            if self._subagent_manager:
                await self._subagent_manager.initialize()
            if self._skill_manager and not self._skill_manager.generation:
                await self._skill_manager.initialize()
            if self._initialized:
                return ()
            if self._hook_engine:
                await self._hook_engine.initialize()
            if self._session_manager:
                await self._guard_io(
                    self._session_manager.cleanup_expired(keep_session_id=self._session_id)
                )
            events = await self._initialize_history(self._recovered_session)
            manager = self._worktree_manager
            if (
                self._query_source == "main"
                and manager
                and manager.config.enabled
                and manager.config.stale_days > 0
                and self._stale_cleanup_task is None
            ):
                self._stale_cleanup_task = asyncio.create_task(self._cleanup_on_start())
            return events

    async def _initialize_history(
        self, recovered: RecoveredSession | None
    ) -> tuple[AgentEvent, ...]:
        events: list[AgentEvent] = []
        if recovered:
            if self._query_source == "main" and self._worktree_manager:
                await self._restore_workspace()
            self._conversation.restore_messages(
                recovered.messages, total_usage=recovered.total_usage
            )
            self._estimated_tokens = self._compactor.token_tracker.estimate_current_tokens(
                recovered.messages
            )
        if self._memory:
            self._memory.prompt_provider.clear_stale_session_notice()
            await self._guard_io(self._memory.initialize(recovered_session=recovered))
        if recovered:
            if recovered.corrupted_lines:
                events.append(
                    SessionNoticeEvent(
                        level="warning",
                        message=f"Skipped {recovered.corrupted_lines} corrupted session lines.",
                    )
                )
            if recovered.repaired_tool_calls:
                events.append(
                    SessionNoticeEvent(
                        level="warning",
                        message=f"Repaired {recovered.repaired_tool_calls} tool calls.",
                    )
                )
            if recovered.is_stale:
                events.append(
                    SessionNoticeEvent(
                        message=f"Session last active {recovered.elapsed_hours:.1f} hours ago."
                    )
                )
            if recovered.messages:
                # History has been restored. A failed context check must not strand
                # the UI on the previous session while the engine writes to this one.
                try:
                    async with Cancellation(None) as cancellation:
                        prompt = await self._assemble_prompt(0, cancellation)
                        if trigger := self._compactor.trigger_for(prompt):
                            result = await self._compact(prompt, trigger, cancellation)
                            events.append(self._compaction_event(result, 0))
                except Exception as exc:
                    events.append(
                        SessionNoticeEvent(
                            level="warning", message=f"Recovery context check failed: {exc}"
                        )
                    )
        self._initialized = True
        await self._fire("session_start")
        events.extend(self._take_notices())
        return tuple(events)

    def _require_idle(self) -> None:
        if self._running:
            raise RuntimeError("AgentLoop is already running.")

    @contextmanager
    def _exclusive_operation(self) -> Iterator[None]:
        self._require_idle()
        self._running = True
        try:
            yield
        finally:
            self._running = False

    def _require_sessions(self) -> SessionManager:
        if self._session_manager is None:
            raise RuntimeError("Session persistence is disabled (--no-session).")
        return self._session_manager

    async def new_session(self) -> str:
        with self._exclusive_operation():
            async with self._initializing:
                active = None
                if self._session_manager:
                    active = await self._session_manager.create_session(
                        provider=self.provider_name, model=self.model_name
                    )
                await self._end_session()
                self._active_session = active
                self._session_id = active.session_id if active else uuid4().hex[:12]
                self._recovered_session = None
                self._conversation.clear()
                self._compactor.reset()
                self._skill_tracker.clear()
                self._estimated_tokens = 0
                if self._memory:
                    self._memory.prompt_provider.clear_stale_session_notice()
                    await self._guard_io(self._memory.refresh_prompt_snapshot())
                self._initialized = True
                await self._fire("session_start")
                return self.session_id

    async def resume_session(self, session_id: str) -> tuple[AgentEvent, ...]:
        with self._exclusive_operation():
            async with self._initializing:
                active, recovered = await self._require_sessions().resume_session(session_id)
                await self._end_session()
                self._active_session = active
                self._session_id = active.session_id
                self._recovered_session = recovered
                self._compactor.reset()
                self._skill_tracker.clear()
                return await self._initialize_history(recovered)

    async def list_sessions(self) -> list[SessionSummary]:
        self._require_idle()
        return await self._require_sessions().list_sessions()

    async def delete_session(self, session_id: str) -> bool:
        with self._exclusive_operation():
            manager = self._require_sessions()
            if session_id == self.session_id:
                raise ValueError(
                    "Cannot delete the currently active session. "
                    "Switch sessions with /clear or /session new first."
                )
            return await manager.delete_session(session_id)

    async def _guard_io(self, operation: Awaitable[object]) -> None:
        try:
            await operation
        except OSError as exc:
            self._notices.append(
                SessionNoticeEvent(level="warning", message=f"Session or memory I/O failed: {exc}")
            )

    def _take_notices(
        self,
    ) -> list[SessionNoticeEvent | HookExecutionEvent | SubAgentEvent | TeamEvent]:
        notices, self._notices = self._notices, []
        return notices

    async def _on_compacted(
        self,
        trigger: CompactionTrigger,
        strategy: CompactionStrategy,
        messages: tuple[Message, ...],
    ) -> None:
        if self._active_session:
            await self._guard_io(
                self._active_session.append_compaction(trigger, strategy, messages)
            )

    async def _compact(
        self,
        prompt: AssembledPrompt,
        trigger: CompactionTrigger,
        cancellation: Cancellation,
        *,
        instructions: str | None = None,
    ) -> CompactionResult:
        result = await self._compactor.compact(
            prompt,
            trigger,
            cancellation,
            instructions=instructions,
            on_compacted=self._on_compacted,
        )
        self._estimated_tokens = result.tokens_after
        if result.status == "completed" and self._memory:
            await self._guard_io(self._memory.refresh_prompt_snapshot())
            await self._assemble_prompt(0, cancellation)
        return result

    async def _commit_assistant(
        self, blocks: list[ContentBlock], usage: TokenUsage | None = None
    ) -> Message:
        if self._active_session:
            message = Message(role="assistant", content=blocks)
            await self._guard_io(self._active_session.append_message(message, usage=usage))
        return self._conversation.commit_assistant_turn(blocks, usage)

    async def _commit_results(self, results: Sequence[ToolResultBlock]) -> None:
        if self._active_session:
            await self._guard_io(self._active_session.append_message(Message.tool_results(results)))
        self._conversation.add_tool_results(results)

    async def compact(
        self, *, instructions: str | None = None, cancel_event: asyncio.Event | None = None
    ) -> CompactionResult:
        try:
            with self._exclusive_operation():
                return await self._manual_compact(instructions, cancel_event)
        except RunCancelled:
            raise asyncio.CancelledError from None

    async def _manual_compact(
        self, instructions: str | None, cancel_event: asyncio.Event | None
    ) -> CompactionResult:
        async with Cancellation(cancel_event) as cancellation:
            cancellation.check()
            prompt = await self._assemble_prompt(0, cancellation)
            result = await self._compact(prompt, "manual", cancellation, instructions=instructions)
            if self._listener:
                for notice in self._take_notices():
                    self._listener(notice)
            return result

    def enter_plan_mode(self) -> bool:
        self._require_idle()
        if self.mode == "plan":
            return False
        self.set_mode("plan")
        return True

    def exit_plan_mode(self) -> AgentMode:
        self._require_idle()
        self.set_mode(self._pre_plan_mode)
        return self.mode

    def set_mode(self, mode: AgentMode) -> None:
        if self._running:
            raise RuntimeError("Cannot change mode while AgentLoop is running.")
        if mode == "plan" and self.mode != "plan":
            self._pre_plan_mode = self.mode
        self._config.mode = mode

    def toggle_mode(self) -> AgentMode:
        modes = CYCLE_PERMISSION_MODES
        index = modes.index(self.mode) if self.mode in modes else -1
        self.set_mode(modes[(index + 1) % len(modes)])
        return self.mode

    @property
    def sandbox_status(self) -> SandboxStatus:
        return self._sandbox.status

    async def init_sandbox(self) -> SandboxStatus:
        return await self._sandbox.initialize()

    async def init_mcp(self) -> tuple[MCPServerStatus, ...]:
        if self._mcp_manager is None:
            return ()
        return await self._mcp_manager.initialize(self._registry)

    async def set_sandbox_mode(self, mode: SandboxMode) -> SandboxStatus:
        if (
            self._running
            or (self._subagent_manager and self._subagent_manager.running_count)
            or (self._team_manager and self._team_manager.working_count)
        ):
            raise RuntimeError("Cannot change sandbox mode while AgentLoop is running.")
        return await self._sandbox.set_mode(mode)

    def respond_permission(self, request_id: str, choice: ApprovalChoice) -> bool:
        pending = self._pending_permissions.get(request_id)
        if (
            pending is None
            or pending.done()
            or choice not in ("allow_once", "deny", "allow_always")
        ):
            return False
        pending.set_result(choice)
        return True

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._stale_cleanup_task:
            self._stale_cleanup_task.cancel()
            await join_tasks(self._stale_cleanup_task)
        try:
            await self._close_team()
            if self._subagent_manager:
                await self._subagent_manager.aclose()
        finally:
            await self._shutdown()

    async def _shutdown(self) -> None:
        for pending in self._pending_permissions.values():
            pending.cancel()
        try:
            if self._hook_engine:
                try:
                    await self._hook_engine.initialize()
                    if self._initialized:
                        await self._fire("session_end")
                    await self._fire("shutdown")
                finally:
                    await self._hook_engine.aclose()
        finally:
            await self._close_services()

    async def _close_services(self) -> None:
        try:
            if self._memory:
                await self._memory.aclose()
        finally:
            try:
                if self._mcp_manager is not None:
                    await self._mcp_manager.aclose()
            finally:
                await self._client.aclose()

    async def run(
        self,
        user_message: str,
        *,
        cancel_event: asyncio.Event | None = None,
        initial_inline_skill: SkillDocument | None = None,
        use_pending_turn: bool = False,
    ) -> AsyncGenerator[AgentEvent, None]:
        if self._running:
            raise RuntimeError("AgentLoop is already running.")
        if cancel_event is not None and cancel_event.is_set():
            yield self._complete("cancelled", 0)
            return

        self._running = True
        try:
            for event in await self.initialize_session():
                yield event
            if use_pending_turn:
                if not self._conversation.has_pending_user_turn:
                    raise ValueError(
                        "use_pending_turn=True requires a pending user message in conversation."
                    )
            else:
                self._conversation.validate_user_turn()
                if self._active_session:
                    await self._guard_io(
                        self._active_session.append_message(Message.user_text(user_message))
                    )
                self._conversation.begin_user_turn(user_message)
            self._turn_cancel_event = cancel_event
            if initial_inline_skill is not None:
                self._activate_inline(initial_inline_skill)
            touched: list[str] = []
            accumulator = StreamTurnAccumulator()
            pending: StreamTurnAccumulator | None = accumulator
            tool_uses: list[ToolUseBlock] = []
            results: dict[str, ToolResultBlock] = {}
            iteration = 0
            final_text = ""
            try:
                async with Cancellation(cancel_event) as cancellation:
                    await cancellation.wait(self._fire("turn_start", message=user_message))
                    await cancellation.wait(self.init_sandbox())
                    await cancellation.wait(self.init_mcp())
                    for next_iteration in range(1, self._config.max_iterations + 1):
                        cancellation.check()
                        iteration = next_iteration
                        await cancellation.wait(self._fire("pre_send", iteration=iteration))
                        prompt = await self._assemble_prompt(iteration, cancellation)
                        provider = self._hook_reminder_provider
                        sent = provider.pending_count if provider else 0
                        subagents = self._subagent_provider
                        sent_subagent = subagents.pending_count if subagents else 0
                        received = False
                        trigger = (
                            None
                            if use_pending_turn and iteration == 1
                            else self._compactor.trigger_for(prompt)
                        )
                        try:
                            for attempt in range(2):
                                if trigger:
                                    yield CompactionStartEvent(
                                        trigger=trigger,
                                        tokens_before=self._estimated_tokens,
                                        context_window=self.context_window_tokens,
                                        iteration=iteration,
                                    )
                                    result = await self._compact(prompt, trigger, cancellation)
                                    if result.status == "completed":
                                        prompt = await self._assemble_prompt(
                                            iteration, cancellation
                                        )
                                        sent = provider.pending_count if provider else 0
                                        sent_subagent = subagents.pending_count if subagents else 0
                                    yield self._compaction_event(result, iteration)
                                for notice in self._take_notices():
                                    yield notice
                                try:
                                    async with aclosing(
                                        self._stream_turn(
                                            prompt, accumulator, iteration, cancellation
                                        )
                                    ) as stream:
                                        async for event in stream:
                                            yield event
                                    received = True
                                    break
                                except _ResponseError as exc:
                                    if (
                                        attempt
                                        or exc.error_code != "prompt_too_long"
                                        or not self._compactor.config.enabled
                                    ):
                                        raise
                                    accumulator = StreamTurnAccumulator()
                                    pending = accumulator
                                    trigger = "emergency"

                            blocks = accumulator.blocks
                            assistant_text = "".join(
                                b.text for b in blocks if isinstance(b, TextBlock)
                            )
                            await cancellation.wait(
                                self._fire(
                                    "post_receive", iteration=iteration, message=assistant_text
                                )
                            )
                        finally:
                            if provider:
                                provider.drain_pending_suffix(sent)
                            if subagents and received:
                                subagents.drain_pending(sent_subagent)
                        stop_reason = accumulator.stop_reason
                        has_calls = classify_turn(blocks, stop_reason) == TurnDecision.CONTINUE
                        iteration_limit = has_calls and iteration == self._config.max_iterations
                        if iteration_limit:
                            assistant = await self._recover_stream(
                                accumulator, "[Max iterations reached]", force=True
                            )
                            assert assistant is not None
                        else:
                            call_ids = [
                                block.id for block in blocks if isinstance(block, ToolUseBlock)
                            ]
                            if len(call_ids) != len(set(call_ids)):
                                raise ValueError("The response contains duplicate tool call IDs.")
                            assistant = await self._commit_assistant(blocks, accumulator.usage)

                        if self._team_provider:
                            self._team_provider.acknowledge_injected()
                        self._compactor.token_tracker.record_api_usage(
                            accumulator.usage, len(prompt.messages)
                        )
                        self._estimated_tokens = self._compactor.estimate(
                            prompt
                        ) + estimate_message_tokens(assistant)
                        pending = None
                        tool_uses = assistant.tool_uses()
                        text = assistant.text_content()
                        yield TurnCompleteEvent(
                            iteration=iteration,
                            stop_reason=stop_reason,
                            has_tool_use=has_calls,
                            text=text,
                        )
                        if iteration_limit:
                            finish_reason: FinishReason = "max_iterations"
                            final_text = text
                            break
                        if not has_calls:
                            finish_reason = (
                                "max_tokens" if is_max_tokens_stop(stop_reason) else "completed"
                            )
                            final_text = text
                            break

                        if self._subagent_manager:
                            from treejcode.multiagent.filters import TEAM_ONLY_TOOLS
                            from treejcode.multiagent.models import ForkParentSnapshot

                            self._turn_fork_snapshot = ForkParentSnapshot(
                                prompt.system_prompt,
                                tuple(
                                    t
                                    for t in prompt.tools or ()
                                    if t["name"] not in TEAM_ONLY_TOOLS
                                ),
                                (*prompt.messages, assistant),
                            )
                        batches = partition_tool_calls(tool_uses, self._registry)
                        policy_error = await cancellation.wait(self._load_permissions())
                        tool_queue: ToolEventQueue = asyncio.Queue()
                        handler = None
                        if self._interactive_permissions and self._approval_handler is None:
                            handler = _EventApprovalHandler(
                                self._pending_permissions, tool_queue, iteration, cancellation
                            )
                        self._turn_approval = handler
                        async with aclosing(
                            execute_tool_batches(
                                batches,
                                config=self._config,
                                cancellation=cancellation,
                                iteration=iteration,
                                results=results,
                                authorize=partial(
                                    self._process_tool,
                                    handler=handler,
                                    policy_error=policy_error,
                                    iteration=iteration,
                                ),
                                events=tool_queue,
                            )
                        ) as tool_events:
                            async for event in tool_events:
                                for notice in self._take_notices():
                                    yield notice
                                yield event
                        self._turn_fork_snapshot = None
                        ordered = await cancellation.wait(
                            enforce_turn_result_budget(
                                [results[call.id] for call in tool_uses],
                                {call.id: call.name for call in tool_uses},
                                config=self._compactor.config,
                                session_id=self._session_id,
                            )
                        )
                        await self._commit_results(ordered)
                        touched.extend(
                            f"{call.name} {call.input.get('path', '')}"[:256] for call in tool_uses
                        )
                        tool_uses = []
                        results.clear()
                        accumulator = StreamTurnAccumulator()
                        pending = accumulator
                    await cancellation.wait(
                        self._fire("turn_end", iteration=iteration, message=final_text)
                    )
            except RunCancelled:
                await self._recover(pending, tool_uses, results, "[Cancelled]")
                finish_reason = "cancelled"
            except Exception as exc:
                await self._recover(pending, tool_uses, results, "[Error]")
                status_code = exc.status_code if isinstance(exc, _ResponseError) else None
                yield AgentErrorEvent(
                    message=str(exc) or type(exc).__name__,
                    status_code=status_code,
                    iteration=iteration,
                )
                finish_reason = "error"
            except BaseException:
                await self._recover(pending, tool_uses, results, "[Cancelled]")
                raise

            for notice in self._take_notices():
                yield notice
            try:
                yield self._complete(finish_reason, iteration, final_text)
            finally:
                if finish_reason == "completed" and self._memory:
                    self._memory.schedule_post_turn(user_message, final_text, touched)
        finally:
            self._turn_fork_snapshot = None
            self._turn_approval = None
            self._turn_allowed_tools = None
            self._turn_cancel_event = None
            self._running = False

    def _compaction_event(
        self, result: CompactionResult, iteration: int
    ) -> CompactionCompleteEvent | CompactionFailedEvent:
        if result.strategy is None:
            return CompactionFailedEvent(
                usage=result.usage,
                trigger=result.trigger,
                reason=result.reason or "No older history to compact.",
                consecutive_failures=self._compactor.consecutive_failures,
                circuit_open=self.compaction_circuit_open,
                iteration=iteration,
            )
        return CompactionCompleteEvent(
            usage=result.usage,
            trigger=result.trigger,
            strategy=result.strategy,
            tokens_before=result.tokens_before,
            tokens_after=self._estimated_tokens,
            messages_before=result.messages_before,
            messages_after=result.messages_after,
            reinjected_files=result.reinjected_files,
            iteration=iteration,
        )

    async def _assemble_prompt(self, iteration: int, cancellation: Cancellation) -> AssembledPrompt:
        if self._environment is None:
            self._environment = await cancellation.wait(
                collect_environment(self._tool_context.cwd, os_name=self._os_name)
            )
        if self._mcp_manager is None:
            tools = self._registry.get_schemas()
            available_tools = tuple(tool.name for tool in self._registry.list_tools())
        else:
            tools = self._mcp_manager.visible_tool_schemas(self._registry)
            available_tools = self._mcp_manager.visible_tool_names(self._registry)
        tools = [schema for schema in tools if self._tool_allowed(schema["name"])]
        available_tools = tuple(name for name in available_tools if self._tool_allowed(name))
        prompt = self._prompt_pipeline.assemble(
            environment=self._environment,
            messages=self._conversation.messages,
            tools=tools or None,
            context=PromptContext(
                cwd=self._tool_context.cwd,
                mode=self.mode,
                plan_file=self._config.plan_file,
                iteration=iteration,
                available_tools=available_tools,
            ),
        )
        if self._verbatim_system_prompt is not None:
            prompt = replace(prompt, system_prompt=self._verbatim_system_prompt)
        if self._fixed_tool_schemas is not None:
            prompt = replace(prompt, tools=self._fixed_tool_schemas)
        self._estimated_tokens = self._compactor.estimate(prompt)
        return prompt

    async def _stream_turn(
        self,
        prompt: AssembledPrompt,
        accumulator: StreamTurnAccumulator,
        iteration: int,
        cancellation: Cancellation,
    ) -> AsyncGenerator[ThinkingDeltaAgentEvent | TextDeltaAgentEvent | UsageAgentEvent, None]:
        previous_usage = self._conversation.total_usage
        demand = asyncio.Event()
        closing = asyncio.Event()
        events: asyncio.Queue[_StreamItem] = asyncio.Queue()
        reader = asyncio.create_task(
            self._read_provider_stream(prompt, demand, closing, events, cancellation)
        )
        try:
            while True:
                cancellation.check()
                demand.set()
                event = await cancellation.wait(events.get())
                if event is None:
                    raise RuntimeError("The response stream ended unexpectedly.")
                if isinstance(event, BaseException):
                    raise event
                accumulator.consume(event)
                match event:
                    case ThinkingDeltaEvent(delta=delta):
                        yield ThinkingDeltaAgentEvent(delta=delta, iteration=iteration)
                    case TextDeltaEvent(delta=delta):
                        yield TextDeltaAgentEvent(delta=delta, iteration=iteration)
                    case UsageEvent():
                        turn_usage = accumulator.usage
                        yield UsageAgentEvent(
                            turn_usage=turn_usage,
                            total_usage=previous_usage + turn_usage,
                            iteration=iteration,
                        )
                    case ErrorEvent():
                        raise _ResponseError(event)
                    case MessageDoneEvent():
                        return
        finally:
            if not reader.done() and not reader.cancelling() and not closing.is_set():
                reader.cancel()
            await join_tasks(reader)

    async def _read_provider_stream(
        self,
        prompt: AssembledPrompt,
        demand: asyncio.Event,
        closing: asyncio.Event,
        events: asyncio.Queue[_StreamItem],
        cancellation: Cancellation,
    ) -> None:
        # Keep stream creation, iteration and closure in one task and read only on demand.
        try:
            cancellation.check()
            stream = self._client.stream_chat(
                system_prompt=prompt.system_prompt,
                messages=prompt.messages,
                tools=prompt.tools,
                model=self._model_override,
            )
            try:
                while True:
                    await demand.wait()
                    demand.clear()
                    cancellation.check()
                    event = await anext(stream, None)
                    if event is None or isinstance(event, (ErrorEvent, MessageDoneEvent)):
                        break
                    events.put_nowait(event)
            finally:
                closing.set()
                close = getattr(stream, "aclose", None)
                if close is not None:
                    await close()
        except (Exception, asyncio.CancelledError) as exc:
            events.put_nowait(exc)
            if isinstance(exc, asyncio.CancelledError):
                raise
        else:
            events.put_nowait(event)

    async def _rule_store(self) -> RuleStore:
        if error := await self._load_permissions():
            raise RuntimeError(error)
        assert self._permissions is not None
        return self._permissions.engine.store

    async def list_permission_rules(self) -> tuple[PermissionRule, ...]:
        return (await self._rule_store()).rules

    async def add_local_allow_rule(self, rule_str: str) -> PermissionRule:
        with self._exclusive_operation():
            store = await self._rule_store()
            rule = parse_rule(rule_str, "allow")
            await asyncio.to_thread(store.add_local_allow, rule_str)
            return rule

    async def _load_permissions(self) -> str | None:
        if self._permissions is None:
            try:
                store = await asyncio.to_thread(
                    RuleStore, self._tool_context.cwd, self._security_config
                )
            except (PermissionConfigError, ValueError, OSError) as exc:
                return str(exc)
            self._permissions = PermissionMiddleware(
                PermissionEngine(
                    store,
                    plan_file=self._config.plan_file,
                    read_only_roots=self._effective_read_only_roots,
                ),
                get_mode=lambda: self.mode,
                sandbox_auto_allow=lambda: self.sandbox_status.effective_mode == "auto_allow",
                approval_handler=self._approval_handler,
                approval_lock=self._approval_lock,
            )
        return None

    async def _process_tool(
        self,
        call: ToolUseBlock,
        execute: TimedExecution,
        *,
        handler: ApprovalHandler | None,
        policy_error: str | None,
        iteration: int = 0,
    ) -> ToolResult:
        result = await self._authorize_tool(
            call, execute, handler=handler, policy_error=policy_error, iteration=iteration
        )
        config = self._compactor.config
        spill = await spill_single_result(
            call.name,
            result.content,
            config=config,
            session_id=self._session_id,
            tool_use_id=call.id,
        )
        return result.model_copy(update={"content": spill.content})

    async def _authorize_tool(
        self,
        call: ToolUseBlock,
        execute: TimedExecution,
        *,
        handler: ApprovalHandler | None,
        policy_error: str | None,
        iteration: int = 0,
    ) -> ToolResult:
        if not self._tool_allowed(call.name):
            return ToolResult(
                content=f"Tool '{call.name}' is not allowed by the active skill.", is_error=True
            )
        if error := self._registry.validate_call(call.name, call.input):
            return error
        hook_ctx = self._hook_context(
            "pre_tool_use",
            iteration=iteration,
            tool_name=call.name,
            tool_args=call.input,
            file_path=extract_file_path(call.name, call.input),
        )
        if self._hook_engine:
            rejection, _ = await self._hook_engine.run_pre_tool_hooks(hook_ctx)
            if rejection:
                return ToolResult(
                    content=f"Tool '{call.name}' rejected by hook '{rejection.hook_id}': "
                    f"{rejection.reason}",
                    is_error=True,
                    metadata={"rejected_by_hook": rejection.hook_id},
                )
        if policy_error is not None:
            return ToolResult(content=f"Permission denied: {policy_error}", is_error=True)
        tool = self._registry.get(call.name)
        assert tool is not None and self._permissions is not None
        if call.name == "Bash" and self._sandbox.requires_wrapper:
            if reason := self._sandbox.unavailable_reason:
                return ToolResult(content=reason, is_error=True)
            if not isinstance(tool, BashTool):
                return ToolResult(
                    content="Bash cannot run without the active OS sandbox.", is_error=True
                )

        async def approved(
            approved_tool: Tool, params: dict[str, Any], context: ToolContext
        ) -> ToolResult:
            started = False

            def mark_started() -> None:
                nonlocal started
                started = True

            result = await execute(
                partial(self._execute_registered, approved_tool, params, context, mark_started)
            )
            if not started:
                return result
            if self._hook_engine:
                post = replace(
                    hook_ctx,
                    event="post_tool_use",
                    tool_result=result.content,
                    is_error=result.is_error,
                    error=result.content if result.is_error else "",
                )
                await self._hook_engine.run_hooks("post_tool_use", post)
            if not result.is_error and approved_tool.name in ("ReadFile", "WriteFile", "EditFile"):

                def record() -> None:
                    self._compactor.file_tracker.record_tool_access(
                        approved_tool.name,
                        params,
                        context,
                        is_error=False,
                        spill_root=spill_root(self._compactor.config),
                    )

                await asyncio.to_thread(record)
            return result

        return await self._permissions(
            tool,
            call.input,
            self._tool_context,
            approved,
            tool_use_id=call.id,
            approval_handler=handler,
        )

    async def _execute_registered(
        self,
        tool: Tool,
        params: dict[str, Any],
        context: ToolContext,
        on_execute: Callable[[], None],
    ) -> ToolResult:
        if tool.name == "Bash" and self._sandbox.requires_wrapper:
            context = replace(context, command_wrapper=self._sandbox)
        return await self._registry.execute(tool.name, params, context, on_execute=on_execute)

    async def _recover_stream(
        self, accumulator: StreamTurnAccumulator, fallback: str, *, force: bool = False
    ) -> Message | None:
        safe_blocks = [block for block in accumulator.blocks if not isinstance(block, ToolUseBlock)]
        for block in safe_blocks:
            if isinstance(block, ThinkingBlock) and not block.signature:
                block.is_partial = True
        has_content = any(
            (isinstance(block, TextBlock) and block.text)
            or (isinstance(block, ThinkingBlock) and block.thinking)
            for block in safe_blocks
        )
        if has_content:
            return await self._commit_assistant(safe_blocks, accumulator.usage)
        if force or any(
            isinstance(block, ToolResultBlock) for block in self._conversation.messages[-1].content
        ):
            return await self._commit_assistant([TextBlock(text=fallback)], accumulator.usage)
        if self._active_session:
            await self._guard_io(self._active_session.append_rollback())
        self._conversation.abort_pending_turn()
        return None

    async def _recover(
        self,
        pending: StreamTurnAccumulator | None,
        tool_uses: Sequence[ToolUseBlock],
        results: dict[str, ToolResultBlock],
        fallback: str,
    ) -> None:
        if pending is not None:
            await self._recover_stream(pending, fallback)
        if tool_uses:
            message = (
                "Tool execution cancelled by user."
                if fallback == "[Cancelled]"
                else "Tool execution interrupted by an error."
            )
            await self._commit_results(
                [
                    results.get(call.id)
                    or ToolResultBlock(tool_use_id=call.id, content=message, is_error=True)
                    for call in tool_uses
                ]
            )
            await self._commit_assistant([TextBlock(text=fallback)])

    def _complete(
        self, reason: FinishReason, iteration: int, final_text: str = ""
    ) -> LoopCompleteEvent:
        return LoopCompleteEvent(
            finish_reason=reason,
            iterations=iteration,
            final_text=final_text,
            total_usage=self._conversation.total_usage,
        )
