import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from treejcode.llm.base import MessageDoneEvent, ToolUseEvent
from treejcode.llm.fake import FakeLLMClient

_ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.usefixtures("isolated_config")


def test_root_entrypoint_reports_missing_key_without_traceback(tmp_path):
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("TREEJCODE_") and key not in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY")
    }
    result = subprocess.run(
        [sys.executable, str(_ROOT / "main.py")],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )

    assert result.returncode == 2
    assert "TREEJCODE_API_KEY" in result.stderr
    assert "ANTHROPIC_API_KEY" in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize(
    ("system_prompt", "expected_start"),
    [
        (" ", "## Role & Instruction Hierarchy"),
        (" Custom system prompt ", "Custom system prompt\n\n"),
    ],
)
def test_main_wires_agent_config_and_default_tools(
    monkeypatch, tmp_path, system_prompt, expected_start
):
    from treejcode import cli

    monkeypatch.setenv("TREEJCODE_PROVIDER", "openai")
    monkeypatch.setenv("TREEJCODE_API_KEY", "synthetic-test-key")
    monkeypatch.setenv("TREEJCODE_SYSTEM_PROMPT", system_prompt)
    monkeypatch.setenv("TREEJCODE_MAX_ITERATIONS", "12")
    monkeypatch.setenv("TREEJCODE_SUBAGENT_FAST_MODEL", "small-model")
    monkeypatch.setenv("TREEJCODE_WORKTREE_STALE_DAYS", "0")
    monkeypatch.setenv("TREEJCODE_CONTEXT_WINDOW", "32000")
    (tmp_path / "test.txt").write_text("CLI working directory")
    client = FakeLLMClient(
        [
            [
                ToolUseEvent(id="read", name="ReadFile", input={"path": "test.txt"}),
                MessageDoneEvent(),
            ],
            [MessageDoneEvent()],
        ]
    )
    launched = []

    def create_client(config):
        assert config.provider == "openai"
        assert config.api_key == "synthetic-test-key"
        return client

    def run(app):
        launched.append(app)
        assert app.agent.conversation.messages == ()
        assert app.agent.config.max_iterations == 12
        assert app.agent.subagent_manager.config.fast_model == "small-model"
        assert app.agent._worktree_manager.config.stale_days == 0
        assert app.agent.context_window_tokens == 32000

        async def complete():
            return [event async for event in app.agent.run("Read the test file")]

        events = asyncio.run(complete())
        assert events[-1].finish_reason == "completed"
        (result,) = [event for event in events if event.type == "tool_result"]
        assert not result.is_error
        assert "CLI working directory" in result.content
        request = client.requests[0]
        assert request.system_prompt.startswith(expected_start)
        assert "\n\n## Environment\n" in request.system_prompt
        assert f"Working directory: {tmp_path}" in request.system_prompt
        assert {schema["name"] for schema in request.tools} == {
            "ReadFile",
            "WriteFile",
            "EditFile",
            "Bash",
            "Glob",
            "Grep",
            "LoadSkill",
            "Agent",
            "TaskOutput",
            "TeamCreate",
        }

    monkeypatch.setattr(cli, "create_llm_client", create_client)
    monkeypatch.setattr("treejcode.ui.app.TreeJCodeApp.run", run)

    assert cli.main() == 0
    assert len(launched) == 1


def test_invalid_config_reports_actionable_error(monkeypatch, capsys):
    from treejcode import cli

    monkeypatch.setenv("TREEJCODE_MAX_TOKENS", "invalid")
    assert cli.main() == 2
    assert "max_tokens" in capsys.readouterr().err


def test_cli_passes_same_sandbox_to_tools_and_interactive_agent(monkeypatch):
    from treejcode import cli

    monkeypatch.setenv("TREEJCODE_API_KEY", "synthetic-test-key")
    monkeypatch.setenv("TREEJCODE_SKILLS_ENABLED", "false")
    wired = {}

    def setup(registry, *, bash_command_wrapper):
        wired["wrapper"] = bash_command_wrapper
        return registry

    def agent(**kwargs):
        wired.update(kwargs)
        return kwargs

    monkeypatch.setattr(cli, "create_llm_client", lambda config: FakeLLMClient([]))
    monkeypatch.setattr(cli, "setup_default_tools", setup)
    monkeypatch.setattr(cli, "AgentLoop", agent)
    monkeypatch.setattr(
        "treejcode.ui.app.TreeJCodeApp", lambda agent: type("App", (), {"run": lambda self: None})()
    )

    assert cli.main() == 0
    assert wired["sandbox"] is wired["wrapper"]
    assert wired["interactive_permissions"] is True
    assert not wired["skill_config"].enabled
    assert wired["security_config"].sandbox_mode == "off"


def test_main_wires_workspace_mcp_and_context_budget(monkeypatch, local_mcp_server):
    from treejcode import cli

    monkeypatch.setenv("TREEJCODE_API_KEY", "synthetic-test-key")
    monkeypatch.setenv("TREEJCODE_CONTEXT_WINDOW", "1000")
    client = FakeLLMClient([[MessageDoneEvent()]])

    def run(app):
        async def complete():
            try:
                statuses = {status.name: status.state for status in await app.agent.init_mcp()}
                assert statuses == {"notes": "connected", "remote": "failed"}
                events = [event async for event in app.agent.run("Question")]
                assert events[-1].finish_reason == "completed"
                names = {schema["name"] for schema in client.requests[0].tools}
                assert "ToolSearch" in names and "mcp__notes__lookup" not in names
            finally:
                await app.agent.aclose()

        asyncio.run(complete())

    monkeypatch.setattr(cli, "create_llm_client", lambda _: client)
    monkeypatch.setattr("treejcode.ui.app.TreeJCodeApp.run", run)
    assert cli.main() == 0


@pytest.fixture(autouse=True)
def isolate_argv(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["treejcode"])


def test_session_cli(tmp_path, monkeypatch, capsys):
    from treejcode import cli
    from treejcode.config import SecurityConfig, SessionConfig
    from treejcode.session import SessionManager
    from treejcode.session.models import Message

    assert cli.main(["--sessions"]) == 0
    assert "session_id" in capsys.readouterr().out
    assert cli.main(["--resume"]) == 2
    assert "sessions" in capsys.readouterr().err
    assert cli.main(["--resume", "../x"]) == 2
    assert "Invalid session ID" in capsys.readouterr().err
    monkeypatch.setenv("TREEJCODE_API_KEY", "fake")
    monkeypatch.setattr(cli, "create_llm_client", lambda _: FakeLLMClient())
    launched = []

    def run(app):
        async def initialize():
            await app.agent.initialize_session()
            launched.append(app.agent.conversation.messages)
            await app.agent.aclose()

        asyncio.run(initialize())

    monkeypatch.setattr("treejcode.ui.app.TreeJCodeApp.run", run)
    now = 1_800_000_000_000
    monkeypatch.setattr("treejcode.session.persistence.now_ms", lambda: now)
    manager = SessionManager(tmp_path, SecurityConfig(), SessionConfig(), clock=lambda: now)
    assert cli.main(["--no-session"]) == 0
    assert not manager.sessions_dir.exists()
    monkeypatch.setenv("TREEJCODE_SESSION_ENABLED", "false")
    assert cli.main([]) == 0 and not manager.sessions_dir.exists()
    monkeypatch.delenv("TREEJCODE_SESSION_ENABLED")
    assert cli.main([]) == 0
    assert len(asyncio.run(manager.list_sessions())) == 1

    async def save():
        nonlocal now
        first, _ = await manager.resume_session()
        await first.append_message(Message.user_text("first preview"))
        now += 1
        second = await manager.create_session()
        await second.append_message(Message.user_text("second preview"))
        return first.session_id

    sid = asyncio.run(save())
    assert cli.main(["--sessions"]) == 0
    table = capsys.readouterr().out
    assert sid in table and "first preview" in table
    assert cli.main(["--resume", sid]) == 0
    assert launched[-1][0].text_content() == "first preview"
    assert cli.main(["--resume"]) == 0
    assert launched[-1][0].text_content() == "second preview"
    assert cli.main(["--resume", "20200101-000000-abcd"]) == 2
    assert "not found" in capsys.readouterr().err


@pytest.mark.parametrize("args,enabled", [([], True), (["--no-hooks"], False)])
def test_cli_hooks(tmp_path, monkeypatch, args, enabled):
    from treejcode import cli

    monkeypatch.setenv("TREEJCODE_API_KEY", "fake")
    root = tmp_path / ".treejcode"
    root.mkdir()
    (root / "config.yaml").write_text(
        "hooks:\n  - event: startup\n    action: {type: command, command: touch launched}\n"
    )
    monkeypatch.setattr(cli, "create_llm_client", lambda config: FakeLLMClient())

    def run(app):
        asyncio.run(app.agent.emit_startup())

    monkeypatch.setattr("treejcode.ui.app.TreeJCodeApp.run", run)
    assert cli.main(["--no-session", *args]) == 0
    assert (tmp_path / "launched").exists() is enabled
