import os
import subprocess
import sys
from pathlib import Path

import pytest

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


def test_main_wires_configured_client_and_system_prompt(monkeypatch):
    from treejcode import cli

    monkeypatch.setenv("TREEJCODE_PROVIDER", "openai")
    monkeypatch.setenv("TREEJCODE_API_KEY", "synthetic-test-key")
    monkeypatch.setenv("TREEJCODE_SYSTEM_PROMPT", "Custom system prompt")
    client = FakeLLMClient()
    launched = []

    def create_client(config):
        assert config.provider == "openai"
        assert config.api_key == "synthetic-test-key"
        return client

    def run(app):
        launched.append(app)
        assert app.client is client
        assert app.conversation.messages == ()
        assert app.system_prompt == "Custom system prompt"

    monkeypatch.setattr(cli, "create_llm_client", create_client)
    monkeypatch.setattr(cli.TreeJCodeApp, "run", run)

    assert cli.main() == 0
    assert len(launched) == 1


def test_invalid_config_reports_actionable_error(monkeypatch, capsys):
    from treejcode import cli

    monkeypatch.setenv("TREEJCODE_MAX_TOKENS", "invalid")
    assert cli.main() == 2
    assert "max_tokens" in capsys.readouterr().err
