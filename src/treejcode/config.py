"""Configuration loaded from the current environment and project .env file."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal, Self

from dotenv.main import DotEnv
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from treejcode.security.models import PermissionMode, SecurityConfig

_PROVIDER_MODELS = {"anthropic": "claude-sonnet-4-6", "openai": "gpt-4o"}
_ENV_FIELDS = {
    "context_window_tokens": "TREEJCODE_CONTEXT_WINDOW",
    "prompt_caching": "TREEJCODE_PROMPT_CACHING",
    "provider": "TREEJCODE_PROVIDER",
    "model": "TREEJCODE_MODEL",
    "base_url": "TREEJCODE_BASE_URL",
    "max_tokens": "TREEJCODE_MAX_TOKENS",
    "thinking_enabled": "TREEJCODE_THINKING_ENABLED",
    "thinking_budget": "TREEJCODE_THINKING_BUDGET",
    "system_prompt": "TREEJCODE_SYSTEM_PROMPT",
    "connect_timeout_seconds": "TREEJCODE_CONNECT_TIMEOUT",
    "read_timeout_seconds": "TREEJCODE_READ_TIMEOUT",
}


_AGENT_ENV_FIELDS = {
    "max_iterations": "TREEJCODE_MAX_ITERATIONS",
    "max_tool_concurrency": "TREEJCODE_MAX_TOOL_CONCURRENCY",
    "plan_file": "TREEJCODE_PLAN_FILE",
    "mode": "TREEJCODE_PERMISSION_MODE",
    "tool_timeout_seconds": "TREEJCODE_TOOL_TIMEOUT",
}

_MCP_ENV_FIELDS = {
    "connect_timeout_seconds": "TREEJCODE_MCP_CONNECT_TIMEOUT",
    "call_timeout_seconds": "TREEJCODE_MCP_CALL_TIMEOUT",
    "context_window_tokens": "TREEJCODE_CONTEXT_WINDOW",
    "defer_threshold_ratio": "TREEJCODE_MCP_DEFER_RATIO",
    "allow_project_mcp": "TREEJCODE_ALLOW_PROJECT_MCP",
}


_SECURITY_ENV_FIELDS = {
    "sandbox_mode": "TREEJCODE_SANDBOX_MODE",
    "sandbox_allow_network": "TREEJCODE_SANDBOX_ALLOW_NETWORK",
    "sandbox_seccomp": "TREEJCODE_SANDBOX_SECCOMP",
    "global_config_dir": "TREEJCODE_GLOBAL_CONFIG_DIR",
}


class LLMConfig(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    provider: Literal["anthropic", "openai"] = "anthropic"
    model: str = Field(default_factory=lambda data: _PROVIDER_MODELS[data["provider"]])
    base_url: str = Field(default_factory=lambda data: f"https://api.{data['provider']}.com")
    api_key: str = Field(default="", repr=False)
    context_window_tokens: int = Field(default=200_000, ge=1000)
    prompt_caching: bool = True
    max_tokens: int = 32768
    thinking_enabled: bool = False
    thinking_budget: int = 16384
    system_prompt: str | None = None
    connect_timeout_seconds: float = 10.0
    read_timeout_seconds: float = 120.0
    write_timeout_seconds: float = 30.0
    pool_timeout_seconds: float = 10.0

    @field_validator("base_url")
    @classmethod
    def normalize_base_url(cls, value: str) -> str:
        return value.rstrip("/")

    @field_validator("system_prompt")
    @classmethod
    def normalize_system_prompt(cls, value: str | None) -> str | None:
        return (value or "").strip() or None

    @model_validator(mode="after")
    def validate_thinking_budget(self) -> Self:
        if (
            self.provider == "anthropic"
            and self.thinking_enabled
            and self.max_tokens <= self.thinking_budget
        ):
            raise ValueError("max_tokens must be greater than thinking_budget")
        return self


type AgentMode = PermissionMode


class AgentConfig(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    max_iterations: int = Field(default=150, ge=1)
    max_tool_concurrency: int = Field(default=8, ge=1)
    mode: AgentMode = "default"
    plan_file: str = "plan.md"
    tool_timeout_seconds: float | None = Field(default=None, gt=0)

    @field_validator("plan_file")
    @classmethod
    def normalize_plan_file(cls, value: str) -> str:
        if not (path := value.strip()):
            raise ValueError("plan_file must not be empty")
        return path


class MCPSettings(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    connect_timeout_seconds: float = Field(default=15.0, gt=0, allow_inf_nan=False)
    call_timeout_seconds: float = Field(default=60.0, gt=0, allow_inf_nan=False)
    context_window_tokens: int = Field(default=200_000, ge=1000)
    defer_threshold_ratio: float = Field(default=0.10, ge=0.0, le=1.0)
    allow_project_mcp: bool = True


_COMPACTION_ENV_FIELDS = {
    "enabled": "TREEJCODE_COMPACTION_ENABLED",
    "spill_enabled": "TREEJCODE_SPILL_ENABLED",
    "spill_dir": "TREEJCODE_SPILL_DIR",
    "single_result_max_chars": "TREEJCODE_SPILL_SINGLE_MAX_CHARS",
    "turn_results_max_chars": "TREEJCODE_SPILL_TURN_MAX_CHARS",
    "summary_output_reserve": "TREEJCODE_COMPACT_SUMMARY_RESERVE",
    "safety_buffer_tokens": "TREEJCODE_COMPACT_SAFETY_BUFFER",
    "force_buffer_tokens": "TREEJCODE_COMPACT_FORCE_BUFFER",
    "keep_recent_tokens": "TREEJCODE_COMPACT_KEEP_RECENT_TOKENS",
    "max_consecutive_failures": "TREEJCODE_COMPACT_MAX_FAILURES",
}


class CompactionConfig(BaseModel):
    enabled: bool = True
    spill_enabled: bool = True
    spill_dir: Path | None = None
    single_result_max_chars: int = Field(default=50_000, ge=2_000)
    turn_results_max_chars: int = Field(default=200_000, ge=4_000)
    preview_head_chars: int = Field(default=2_000, ge=200)
    preview_tail_chars: int = Field(default=1_000, ge=200)
    summary_output_reserve: int = Field(default=20_000, ge=512)
    safety_buffer_tokens: int = Field(default=13_000, ge=256)
    force_buffer_tokens: int = Field(default=3_000, ge=128)
    keep_recent_tokens: int = Field(default=20_000, ge=512)
    max_consecutive_failures: int = Field(default=3, ge=1)
    reinject_max_files: int = Field(default=5, ge=0)
    reinject_file_max_tokens: int = Field(default=5_000, ge=256)
    reinject_total_max_tokens: int = Field(default=25_000, ge=512)


class SessionConfig(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    enabled: bool = True
    retention_days: int = Field(default=30, ge=0)  # 0 disables automatic deletion
    stale_hours: float = Field(default=24.0, gt=0, allow_inf_nan=False)


class MemoryConfig(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    instructions_enabled: bool = True
    max_include_depth: int = Field(default=5, ge=0, le=20)
    max_instructions_chars: int = Field(default=64_000, ge=1_000)

    auto_memory_enabled: bool = True
    index_max_lines: int = Field(default=200, ge=10)
    index_max_bytes: int = Field(default=25_000, ge=1_024)
    index_entry_max_chars: int = Field(default=150, ge=32)

    consolidation_enabled: bool = True
    consolidation_interval_hours: float = Field(default=24.0, gt=0, allow_inf_nan=False)
    consolidation_scan_throttle_minutes: float = Field(default=10.0, ge=0, allow_inf_nan=False)
    consolidation_min_sessions: int = Field(default=5, ge=1)
    consolidation_lock_timeout_hours: float = Field(default=1.0, gt=0, allow_inf_nan=False)
    consolidation_max_iterations: int = Field(default=12, ge=1, le=30)


_SESSION_ENV_FIELDS = {
    "enabled": "TREEJCODE_SESSION_ENABLED",
    "retention_days": "TREEJCODE_SESSION_RETENTION_DAYS",
    "stale_hours": "TREEJCODE_SESSION_STALE_HOURS",
}

_MEMORY_ENV_FIELDS = {
    "instructions_enabled": "TREEJCODE_INSTRUCTIONS_ENABLED",
    "max_include_depth": "TREEJCODE_MAX_INCLUDE_DEPTH",
    "max_instructions_chars": "TREEJCODE_MAX_INSTRUCTIONS_CHARS",
    "auto_memory_enabled": "TREEJCODE_AUTO_MEMORY_ENABLED",
    "index_max_lines": "TREEJCODE_MEMORY_INDEX_MAX_LINES",
    "index_max_bytes": "TREEJCODE_MEMORY_INDEX_MAX_BYTES",
    "consolidation_enabled": "TREEJCODE_MEMORY_CONSOLIDATION_ENABLED",
    "consolidation_interval_hours": "TREEJCODE_MEMORY_CONSOLIDATION_INTERVAL_HOURS",
    "consolidation_scan_throttle_minutes": "TREEJCODE_MEMORY_CONSOLIDATION_SCAN_THROTTLE_MINUTES",
    "consolidation_min_sessions": "TREEJCODE_MEMORY_CONSOLIDATION_MIN_SESSIONS",
    "consolidation_lock_timeout_hours": "TREEJCODE_MEMORY_CONSOLIDATION_LOCK_TIMEOUT_HOURS",
    "consolidation_max_iterations": "TREEJCODE_MEMORY_CONSOLIDATION_MAX_ITERATIONS",
}


_SKILL_ENV_FIELDS = {
    "enabled": "TREEJCODE_SKILLS_ENABLED",
    "fork_max_iterations": "TREEJCODE_SKILL_FORK_MAX_ITERATIONS",
}


class SkillConfig(BaseModel):
    enabled: bool = True
    max_body_bytes: int = Field(default=65_536, ge=1024)
    max_description_chars: int = Field(default=240, ge=32)
    catalog_max_chars: int = Field(default=8_000, ge=500)
    max_resource_files: int = Field(default=50, ge=1)
    fork_max_iterations: int = Field(default=20, ge=1)
    reinject_skill_max_tokens: int = Field(default=5_000, ge=256)
    reinject_total_max_tokens: int = Field(default=15_000, ge=512)


_HOOK_ENV_FIELDS = {
    "enabled": "TREEJCODE_HOOKS_ENABLED",
    "allow_project_hooks": "TREEJCODE_ALLOW_PROJECT_HOOKS",
    "default_timeout_seconds": "TREEJCODE_HOOK_DEFAULT_TIMEOUT",
}


class HookConfig(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    enabled: bool = True
    allow_project_hooks: bool = True
    default_timeout_seconds: float = Field(default=10.0, gt=0, allow_inf_nan=False)
    max_output_bytes: int = Field(default=65_536, ge=1024)
    drain_timeout_seconds: float = Field(default=5.0, gt=0, allow_inf_nan=False)


class SubAgentConfig(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    enabled: bool = True
    allow_project_agents: bool = True
    enable_verification_agent: bool = False
    default_max_turns: int = Field(default=20, ge=1, le=100)
    max_turns_limit: int = Field(default=50, ge=1, le=200)
    max_depth: int = Field(default=2, ge=1, le=3)
    max_background_tasks: int = Field(default=8, ge=1, le=64)
    drain_timeout_seconds: float = Field(default=5.0, gt=0, allow_inf_nan=False)
    hook_agent_max_iterations: int = Field(default=5, ge=1, le=15)
    max_body_bytes: int = Field(default=65_536, ge=1024)
    max_description_chars: int = Field(default=240, ge=32)
    catalog_max_chars: int = Field(default=6_000, ge=500)
    fast_model: str | None = None
    model_aliases: dict[str, str] = Field(default_factory=dict)

    @field_validator("fast_model")
    @classmethod
    def normalize_fast_model(cls, value: str | None) -> str | None:
        return (value or "").strip() or None


_SUBAGENT_ENV_FIELDS = {
    "enabled": "TREEJCODE_SUBAGENTS_ENABLED",
    "allow_project_agents": "TREEJCODE_ALLOW_PROJECT_AGENTS",
    "enable_verification_agent": "TREEJCODE_ENABLE_VERIFICATION_AGENT",
    "default_max_turns": "TREEJCODE_SUBAGENT_DEFAULT_MAX_TURNS",
    "max_background_tasks": "TREEJCODE_SUBAGENT_MAX_BACKGROUND_TASKS",
    "fast_model": "TREEJCODE_SUBAGENT_FAST_MODEL",
}


class WorktreeConfig(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    enabled: bool = True
    worktree_dir_name: str = "worktrees"
    stale_days: int = Field(default=7, ge=0, le=365)  # 0 disables startup stale cleanup
    symlink_directories: tuple[str, ...] = ("node_modules", ".venv", "venv", "vendor")
    copy_ignored_files: tuple[str, ...] = ()
    max_copy_file_bytes: int = Field(default=1_048_576, ge=1024)  # 1 MiB per file
    max_copy_files: int = Field(default=50, ge=0, le=500)
    git_timeout_seconds: float = Field(default=30.0, gt=0, allow_inf_nan=False)

    @field_validator("worktree_dir_name")
    @classmethod
    def normalize_dir_name(cls, value: str) -> str:
        name = value.strip()
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            raise ValueError("worktree_dir_name must be a single safe directory name")
        return name

    @field_validator("symlink_directories", "copy_ignored_files", mode="before")
    @classmethod
    def split_entries(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(part.strip() for part in value.split(",") if part.strip())
        return value


_WORKTREE_ENV_FIELDS = {
    "enabled": "TREEJCODE_WORKTREE_ENABLED",
    "stale_days": "TREEJCODE_WORKTREE_STALE_DAYS",
    "symlink_directories": "TREEJCODE_WORKTREE_SYMLINK_DIRS",
    "copy_ignored_files": "TREEJCODE_WORKTREE_COPY_FILES",
    "git_timeout_seconds": "TREEJCODE_WORKTREE_GIT_TIMEOUT",
}


class TeamConfig(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    enabled: bool = True
    teams_dir_name: str = "teams"
    max_teammates: int = Field(default=4, ge=1, le=16)
    max_tasks: int = Field(default=50, ge=1, le=500)
    max_wakes_per_teammate: int = Field(default=12, ge=1, le=100)
    default_max_turns_per_wake: int = Field(default=15, ge=1, le=100)
    max_turns_per_wake_limit: int = Field(default=40, ge=1, le=200)
    max_message_chars: int = Field(default=16_000, ge=256, le=100_000)
    default_wait_timeout_seconds: float = Field(default=60.0, gt=0, le=300.0, allow_inf_nan=False)
    drain_timeout_seconds: float = Field(default=5.0, gt=0, allow_inf_nan=False)

    @field_validator("teams_dir_name")
    @classmethod
    def normalize_dir_name(cls, value: str) -> str:
        name = value.strip()
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            raise ValueError("teams_dir_name must be a single safe directory name")
        return name


_TEAM_ENV_FIELDS = {
    "enabled": "TREEJCODE_TEAM_ENABLED",
    "max_teammates": "TREEJCODE_TEAM_MAX_TEAMMATES",
    "max_wakes_per_teammate": "TREEJCODE_TEAM_MAX_WAKES",
    "default_max_turns_per_wake": "TREEJCODE_TEAM_DEFAULT_MAX_TURNS",
}


class AppConfig(BaseModel):
    team: TeamConfig = Field(default_factory=TeamConfig)
    worktree: WorktreeConfig = Field(default_factory=WorktreeConfig)
    subagents: SubAgentConfig = Field(default_factory=SubAgentConfig)
    hooks: HookConfig = Field(default_factory=HookConfig)
    skills: SkillConfig = Field(default_factory=SkillConfig)
    session: SessionConfig = Field(default_factory=SessionConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    llm: LLMConfig
    agent: AgentConfig = Field(default_factory=AgentConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    mcp: MCPSettings = Field(default_factory=MCPSettings)

    compaction: CompactionConfig = Field(default_factory=CompactionConfig)

    @model_validator(mode="after")
    def align_windows(self) -> Self:
        if "context_window_tokens" not in self.mcp.model_fields_set:
            self.mcp = self.mcp.model_copy(
                update={"context_window_tokens": self.llm.context_window_tokens}
            )
        return self

    @classmethod
    def from_env(cls) -> Self:
        """Read .env defaults without changing the process environment."""
        defaults = DotEnv(".env", override=False, encoding="utf-8").dict()
        settings = {key: value for key, value in defaults.items() if value is not None}
        settings.update(os.environ)
        values = {field: settings[key] for field, key in _ENV_FIELDS.items() if key in settings}

        provider = values.get("provider", "anthropic")
        values["api_key"] = (
            settings.get("TREEJCODE_API_KEY") or settings.get(f"{provider.upper()}_API_KEY") or ""
        )
        agent_values = {
            field: settings[key] for field, key in _AGENT_ENV_FIELDS.items() if key in settings
        }
        security_values = {
            field: settings[key] for field, key in _SECURITY_ENV_FIELDS.items() if key in settings
        }
        return cls(
            team=TeamConfig.model_validate(
                {field: settings[key] for field, key in _TEAM_ENV_FIELDS.items() if key in settings}
            ),
            worktree=WorktreeConfig.model_validate(
                {
                    field: settings[key]
                    for field, key in _WORKTREE_ENV_FIELDS.items()
                    if key in settings
                }
            ),
            subagents=SubAgentConfig.model_validate(
                {
                    field: settings[key]
                    for field, key in _SUBAGENT_ENV_FIELDS.items()
                    if key in settings
                }
            ),
            hooks=HookConfig.model_validate(
                {field: settings[key] for field, key in _HOOK_ENV_FIELDS.items() if key in settings}
            ),
            skills=SkillConfig.model_validate(
                {
                    field: settings[key]
                    for field, key in _SKILL_ENV_FIELDS.items()
                    if key in settings
                }
            ),
            session=SessionConfig.model_validate(
                {
                    field: settings[key]
                    for field, key in _SESSION_ENV_FIELDS.items()
                    if key in settings
                }
            ),
            memory=MemoryConfig.model_validate(
                {
                    field: settings[key]
                    for field, key in _MEMORY_ENV_FIELDS.items()
                    if key in settings
                }
            ),
            compaction=CompactionConfig.model_validate(
                {
                    field: settings[key]
                    for field, key in _COMPACTION_ENV_FIELDS.items()
                    if key in settings
                }
            ),
            llm=LLMConfig.model_validate(values),
            agent=AgentConfig.model_validate(agent_values),
            mcp=MCPSettings.model_validate(
                {field: settings[key] for field, key in _MCP_ENV_FIELDS.items() if key in settings}
            ),
            security=SecurityConfig.model_validate(
                {
                    **security_values,
                    "sandbox_explicit": "sandbox_mode" in security_values,
                    "extra_allowed_roots": tuple(
                        root
                        for root in settings.get("TREEJCODE_ALLOWED_ROOTS", "").split(os.pathsep)
                        if root
                    ),
                }
            ),
        )
