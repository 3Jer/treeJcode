from pathlib import Path

import pytest


def _write_config(root: Path, text: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "config.yaml").write_text(text, encoding="utf-8")


def test_project_overrides_entire_entry_and_can_be_disabled(tmp_path, monkeypatch):
    from treejcode.config import MCPSettings
    from treejcode.mcp.config import load_mcp_configs
    from treejcode.mcp.models import MCPConfigError
    from treejcode.security.models import SecurityConfig

    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    _write_config(home / ".treejcode", "mcp_servers: {copy: {command: user, args: [base]}}")
    _write_config(tmp_path / ".treejcode", "mcp_servers: {copy: {url: 'http://example.test'}}")

    entries, errors = load_mcp_configs(tmp_path, SecurityConfig(), MCPSettings())
    assert not errors
    assert isinstance(entries["copy"], MCPConfigError)
    assert "Streamable HTTP" in str(entries["copy"])

    entries, errors = load_mcp_configs(
        tmp_path, SecurityConfig(), MCPSettings(allow_project_mcp=False)
    )
    assert not errors
    assert entries["copy"].command == "user"
    assert entries["copy"].args == ("base",)

    _write_config(
        tmp_path / ".treejcode", "other: ignored\nmcp_servers: {copy: {command: project}}"
    )
    entries, errors = load_mcp_configs(tmp_path, SecurityConfig(), MCPSettings())
    assert not errors
    assert entries["copy"].command == "project"
    assert entries["copy"].args == ()


@pytest.mark.parametrize("invalid", ["mcp_servers: [", "[invalid]", "mcp_servers: []"])
def test_bad_config_file_preserves_other_scope(tmp_path, invalid):
    from treejcode.config import MCPSettings
    from treejcode.mcp.config import load_mcp_configs
    from treejcode.security.models import SecurityConfig

    user = tmp_path / "user"
    _write_config(user, invalid)
    _write_config(tmp_path / ".treejcode", "mcp_servers: {bad: 2, good: {command: python}}")
    entries, errors = load_mcp_configs(
        tmp_path, SecurityConfig(global_config_dir=user), MCPSettings()
    )
    assert entries["good"].command == "python"
    assert "mapping" in str(entries["bad"])
    assert len(errors) == 1 and str(user / "config.yaml") in str(errors[0])


def test_resolve_expands_and_scrubs_credentials(tmp_path):
    from treejcode.mcp.config import MCPServerConfig, resolve_server_config
    from treejcode.mcp.models import MCPConfigError

    environ = {
        "TREEJCODE_API_KEY": "host",
        "OPENAI_API_KEY": "open",
        "ANTHROPIC_API_KEY": "anth",
        "TOKEN": "demo",
        "PATH": "/bin",
    }
    config = MCPServerConfig(
        command=" python ",
        args=("file-${TOKEN}",),
        cwd="fixtures",
        env={"ANTHROPIC_API_KEY": "${ANTHROPIC_API_KEY}", "ARG": "${TOKEN}:${TOKEN}"},
    )
    resolved = resolve_server_config(config, tmp_path, environ)
    assert resolved.command == "python"
    assert resolved.args == ("file-demo",)
    assert resolved.cwd == tmp_path / "fixtures"
    assert resolved.env == {
        "ANTHROPIC_API_KEY": "anth",
        "PATH": "/bin",
        "TOKEN": "demo",
        "ARG": "demo:demo",
    }
    assert "TREEJCODE_API_KEY" in environ

    with pytest.raises(MCPConfigError, match="Missing required environment variable: MISSING"):
        resolve_server_config(MCPServerConfig(command="python", args=("${MISSING}",)), tmp_path, {})


def test_invalid_yaml_server_name_does_not_shadow_valid_string_name(tmp_path):
    from treejcode.config import MCPSettings
    from treejcode.mcp.config import load_mcp_configs
    from treejcode.security.models import SecurityConfig

    user = tmp_path / "user"
    _write_config(user, 'mcp_servers: {"True": {command: python}, true: 42}')
    entries, errors = load_mcp_configs(
        tmp_path, SecurityConfig(global_config_dir=user), MCPSettings()
    )
    assert entries["True"].command == "python"
    assert len(errors) == 1 and "server name" in str(errors[0])
