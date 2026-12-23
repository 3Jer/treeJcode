import os

import pytest
from pydantic import ValidationError

pytestmark = pytest.mark.usefixtures("isolated_config")


@pytest.mark.parametrize(
    ("provider", "key_name", "model", "url"),
    [
        ("anthropic", "ANTHROPIC_API_KEY", "claude-sonnet-4-6", "https://api.anthropic.com"),
        ("openai", "OPENAI_API_KEY", "gpt-4o", "https://api.openai.com"),
    ],
)
def test_provider_defaults_and_key_fallback(monkeypatch, provider, key_name, model, url):
    from treejcode.config import AppConfig

    if provider == "openai":
        monkeypatch.setenv("TREEJCODE_PROVIDER", provider)
    monkeypatch.setenv(key_name, "provider-test-key")
    monkeypatch.setenv("TREEJCODE_API_KEY", "")

    config = AppConfig.from_env().llm

    assert (config.provider, config.model, config.base_url) == (provider, model, url)
    assert config.api_key == "provider-test-key"
    assert config.max_tokens == 16384
    assert config.thinking_enabled is False
    assert config.thinking_budget == 2048
    assert config.system_prompt is None
    assert (
        config.connect_timeout_seconds,
        config.read_timeout_seconds,
        config.write_timeout_seconds,
        config.pool_timeout_seconds,
    ) == (10.0, 120.0, 30.0, 10.0)


@pytest.mark.parametrize(
    ("value", "expected"), [("   ", None), ("  Custom prompt  ", "Custom prompt")]
)
def test_system_prompt_from_environment_is_normalized(monkeypatch, value, expected):
    from treejcode.config import AppConfig, LLMConfig

    assert LLMConfig().system_prompt is None
    assert LLMConfig(system_prompt=value).system_prompt == expected
    monkeypatch.setenv("TREEJCODE_SYSTEM_PROMPT", value)
    assert AppConfig.from_env().llm.system_prompt == expected


def test_dotenv_loads_settings_without_overriding_process_environment(monkeypatch, tmp_path):
    from treejcode.config import AppConfig

    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "TREEJCODE_PROVIDER=openai\n"
        "TREEJCODE_MODEL=custom-model\n"
        "TREEJCODE_BASE_URL=https://example.test/v1///\n"
        "TREEJCODE_API_KEY=file-test-key\n"
        "TREEJCODE_MAX_TOKENS=5000\n"
        "TREEJCODE_THINKING_ENABLED=true\n"
        "TREEJCODE_THINKING_BUDGET=6000\n"
        "TREEJCODE_SYSTEM_PROMPT=Custom prompt\n"
        "TREEJCODE_CONNECT_TIMEOUT=1.5\n"
        "TREEJCODE_READ_TIMEOUT=75\n"
        "OPENAI_API_KEY=fallback-test-key\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("TREEJCODE_API_KEY", "process-test-key")

    config = AppConfig.from_env().llm

    assert (config.provider, config.model, config.base_url) == (
        "openai",
        "custom-model",
        "https://example.test/v1",
    )
    assert config.api_key == "process-test-key"
    assert (config.max_tokens, config.thinking_enabled, config.thinking_budget) == (
        5000,
        True,
        6000,
    )
    assert config.system_prompt == "Custom prompt"
    assert (config.connect_timeout_seconds, config.read_timeout_seconds) == (1.5, 75.0)
    assert "TREEJCODE_MODEL" not in os.environ
    dotenv.write_text("TREEJCODE_MODEL=next-model\n", encoding="utf-8")
    assert AppConfig.from_env().llm.model == "next-model"


@pytest.mark.parametrize("budget", [16384, 16385])
def test_anthropic_thinking_requires_budget_below_max_tokens(budget):
    from treejcode.config import LLMConfig

    with pytest.raises(ValueError, match="max_tokens must be greater than thinking_budget"):
        LLMConfig(thinking_enabled=True, thinking_budget=budget)


def test_anthropic_thinking_budget_is_only_validated_when_enabled():
    from treejcode.config import LLMConfig

    assert LLMConfig(max_tokens=100).max_tokens == 100


def test_dotenv_interpolation_prefers_the_process_environment(monkeypatch, tmp_path):
    from treejcode.config import AppConfig

    (tmp_path / ".env").write_text(
        "TREEJCODE_PROVIDER=openai\n"
        "OPENAI_API_KEY=file-test-key\n"
        "TREEJCODE_API_KEY=${OPENAI_API_KEY}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENAI_API_KEY", "process-test-key")

    assert AppConfig.from_env().llm.api_key == "process-test-key"


def test_agent_defaults_preserve_existing_app_construction():
    from treejcode.config import AgentConfig, AppConfig, LLMConfig

    assert AppConfig(llm=LLMConfig()).agent == AgentConfig(
        max_iterations=150,
        max_tool_concurrency=8,
        mode="default",
        plan_file="plan.md",
        tool_timeout_seconds=None,
    )


@pytest.mark.parametrize(
    "options",
    [
        {"max_iterations": 0},
        {"max_tool_concurrency": 0},
        {"plan_file": "   "},
        {"tool_timeout_seconds": 0},
        {"mode": "invalid"},
    ],
)
def test_agent_config_rejects_invalid_options(options):
    from treejcode.config import AgentConfig

    with pytest.raises(ValidationError):
        AgentConfig(**options)


def test_agent_config_reads_environment(monkeypatch, isolated_config):
    from treejcode.config import AppConfig

    monkeypatch.setenv("TREEJCODE_MAX_ITERATIONS", "7")
    monkeypatch.setenv("TREEJCODE_MAX_TOOL_CONCURRENCY", "3")
    monkeypatch.setenv("TREEJCODE_PLAN_FILE", "  implementation.md ")
    monkeypatch.setenv("TREEJCODE_TOOL_TIMEOUT", "1.5")

    agent = AppConfig.from_env().agent
    assert (agent.max_iterations, agent.max_tool_concurrency) == (7, 3)
    assert agent.plan_file == "implementation.md"
    assert agent.tool_timeout_seconds == 1.5


def test_security_configuration_from_environment(isolated_config, monkeypatch, tmp_path):
    from treejcode.config import AppConfig

    monkeypatch.setenv("TREEJCODE_PERMISSION_MODE", "acceptEdits")
    monkeypatch.setenv("TREEJCODE_SANDBOX_MODE", "enabled")
    monkeypatch.setenv("TREEJCODE_SANDBOX_ALLOW_NETWORK", "yes")
    monkeypatch.setenv("TREEJCODE_SANDBOX_SECCOMP", "0")
    monkeypatch.setenv("TREEJCODE_ALLOWED_ROOTS", "src:tests")
    monkeypatch.setenv("TREEJCODE_GLOBAL_CONFIG_DIR", str(tmp_path / "global"))
    config = AppConfig.from_env()
    assert config.agent.mode == "acceptEdits"
    assert config.security.sandbox_mode == "enabled"
    assert config.security.sandbox_explicit
    assert config.security.sandbox_allow_network
    assert not config.security.sandbox_seccomp
    assert config.security.extra_allowed_roots == ("src", "tests")
    assert config.security.global_config_dir == tmp_path / "global"


def test_default_sandbox_is_implicit(isolated_config, monkeypatch):
    from treejcode.config import AppConfig

    monkeypatch.delenv("TREEJCODE_SANDBOX_MODE")
    config = AppConfig.from_env()
    assert config.security.sandbox_mode == "auto_allow"
    assert not config.security.sandbox_explicit
    assert not config.security.sandbox_allow_network
    assert config.security.sandbox_seccomp


def test_mcp_settings_from_env(monkeypatch, tmp_path):
    from treejcode.config import AppConfig

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TREEJCODE_MCP_CONNECT_TIMEOUT", "2")
    monkeypatch.setenv("TREEJCODE_MCP_CALL_TIMEOUT", "3")
    monkeypatch.setenv("TREEJCODE_CONTEXT_WINDOW", "4000")
    monkeypatch.setenv("TREEJCODE_MCP_DEFER_RATIO", "0.2")
    monkeypatch.setenv("TREEJCODE_ALLOW_PROJECT_MCP", "false")

    assert AppConfig.from_env().mcp.model_dump() == {
        "connect_timeout_seconds": 2.0,
        "call_timeout_seconds": 3.0,
        "context_window_tokens": 4000,
        "defer_threshold_ratio": 0.2,
        "allow_project_mcp": False,
    }


def test_shared_context_and_compaction_config(monkeypatch):
    from treejcode.config import AppConfig, MCPSettings

    monkeypatch.setenv("TREEJCODE_CONTEXT_WINDOW", "32000")
    monkeypatch.setenv("TREEJCODE_PROMPT_CACHING", "false")
    monkeypatch.setenv("TREEJCODE_COMPACT_MAX_FAILURES", "4")
    config = AppConfig.from_env()
    assert config.llm.context_window_tokens == config.mcp.context_window_tokens == 32000
    assert not config.llm.prompt_caching and config.compaction.max_consecutive_failures == 4
    assert AppConfig(llm=config.llm).mcp.context_window_tokens == 32000
    assert (
        AppConfig(
            llm=config.llm, mcp=MCPSettings(context_window_tokens=4000)
        ).mcp.context_window_tokens
        == 4000
    )


def test_memory_config(monkeypatch):
    from treejcode.config import AppConfig

    cfg = AppConfig.from_env()
    assert cfg.session.retention_days == 30 and cfg.memory.max_include_depth == 5
    for key, value in {
        "SESSION_ENABLED": "false",
        "SESSION_RETENTION_DAYS": "0",
        "SESSION_STALE_HOURS": "3.5",
        "INSTRUCTIONS_ENABLED": "false",
        "MAX_INCLUDE_DEPTH": "2",
        "MAX_INSTRUCTIONS_CHARS": "1024",
        "AUTO_MEMORY_ENABLED": "false",
        "MEMORY_INDEX_MAX_LINES": "20",
        "MEMORY_INDEX_MAX_BYTES": "1250",
        "MEMORY_CONSOLIDATION_ENABLED": "false",
        "MEMORY_CONSOLIDATION_INTERVAL_HOURS": "2",
        "MEMORY_CONSOLIDATION_SCAN_THROTTLE_MINUTES": "0",
        "MEMORY_CONSOLIDATION_MIN_SESSIONS": "7",
        "MEMORY_CONSOLIDATION_LOCK_TIMEOUT_HOURS": "3",
        "MEMORY_CONSOLIDATION_MAX_ITERATIONS": "8",
    }.items():
        monkeypatch.setenv("TREEJCODE_" + key, value)
    cfg = AppConfig.from_env()
    assert cfg.session.model_dump() == dict(enabled=False, retention_days=0, stale_hours=3.5)
    assert cfg.memory.model_dump() == dict(
        instructions_enabled=False,
        max_include_depth=2,
        max_instructions_chars=1024,
        auto_memory_enabled=False,
        index_max_lines=20,
        index_max_bytes=1250,
        index_entry_max_chars=150,
        consolidation_enabled=False,
        consolidation_interval_hours=2,
        consolidation_scan_throttle_minutes=0,
        consolidation_min_sessions=7,
        consolidation_lock_timeout_hours=3,
        consolidation_max_iterations=8,
    )
    monkeypatch.setenv("TREEJCODE_SESSION_STALE_HOURS", "nan")
    with pytest.raises(ValidationError):
        AppConfig.from_env()


def test_hooks_config(monkeypatch):
    from treejcode.config import AppConfig

    defaults = AppConfig.from_env().hooks
    assert defaults.enabled and defaults.allow_project_hooks
    assert (
        defaults.default_timeout_seconds,
        defaults.max_output_bytes,
        defaults.drain_timeout_seconds,
    ) == (10, 65536, 5)
    monkeypatch.setenv("TREEJCODE_HOOKS_ENABLED", "0")
    monkeypatch.setenv("TREEJCODE_ALLOW_PROJECT_HOOKS", "false")
    monkeypatch.setenv("TREEJCODE_HOOK_DEFAULT_TIMEOUT", "1.5")
    config = AppConfig.from_env()
    assert not config.hooks.enabled and not config.hooks.allow_project_hooks
    assert config.hooks.default_timeout_seconds == 1.5
    monkeypatch.setenv("TREEJCODE_HOOK_DEFAULT_TIMEOUT", "inf")
    with pytest.raises(ValidationError):
        AppConfig.from_env()


def test_subagent_env(monkeypatch):
    from treejcode.config import AppConfig

    for key, value in {
        "SUBAGENTS_ENABLED": "false",
        "ALLOW_PROJECT_AGENTS": "0",
        "ENABLE_VERIFICATION_AGENT": "true",
        "SUBAGENT_DEFAULT_MAX_TURNS": "7",
        "SUBAGENT_MAX_BACKGROUND_TASKS": "3",
        "SUBAGENT_FAST_MODEL": "  small  ",
        "PERMISSION_MODE": "dontAsk",
    }.items():
        monkeypatch.setenv("TREEJCODE_" + key, value)
    app = AppConfig.from_env()
    cfg = app.subagents
    assert app.agent.mode == "dontAsk"
    assert not cfg.enabled and not cfg.allow_project_agents and cfg.enable_verification_agent
    assert (cfg.default_max_turns, cfg.max_background_tasks, cfg.fast_model) == (7, 3, "small")


def test_worktree_config(monkeypatch):
    from treejcode.config import AppConfig

    for name, value in dict(
        ENABLED="false",
        STALE_DAYS="0",
        SYMLINK_DIRS="a, b,",
        COPY_FILES="dist/*, a",
        GIT_TIMEOUT="1.5",
    ).items():
        monkeypatch.setenv("TREEJCODE_WORKTREE_" + name, value)
    cfg = AppConfig.from_env().worktree
    assert not cfg.enabled and cfg.stale_days == 0 and cfg.git_timeout_seconds == 1.5
    assert cfg.symlink_directories == ("a", "b") and cfg.copy_ignored_files == ("dist/*", "a")
    for name in ("", "..", "a/b", "a\\b"):
        with pytest.raises(ValidationError):
            type(cfg)(worktree_dir_name=name)
