"""Read and resolve MCP server configuration in an explicit workspace."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from treejcode.config import MCPSettings
from treejcode.mcp.models import MCPConfigError
from treejcode.security.models import SecurityConfig
from treejcode.security.path_sandbox import config_roots

_ENV_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_LLM_CREDENTIALS = frozenset(("TREEJCODE_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"))


class MCPServerConfig(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    command: str
    args: tuple[str, ...] = ()
    env: dict[str, str] = Field(default_factory=dict, repr=False)
    cwd: str | None = None
    enabled: bool = True

    @field_validator("command")
    @classmethod
    def nonempty_command(cls, value: str) -> str:
        if not (command := value.strip()):
            raise ValueError("command must not be empty")
        return command


@dataclass(frozen=True, slots=True)
class ResolvedMCPServerConfig:
    command: str
    args: tuple[str, ...]
    cwd: Path
    env: dict[str, str] = field(repr=False)


def load_mcp_configs(
    cwd: Path, security_config: SecurityConfig, settings: MCPSettings
) -> tuple[dict[str, MCPServerConfig | MCPConfigError], tuple[MCPConfigError, ...]]:
    """Merge definitions by name and report invalid files independently."""
    project, user = config_roots(cwd, security_config)
    roots = (user, project) if settings.allow_project_mcp else (user,)
    merged: dict[Any, Any] = {}
    errors: list[MCPConfigError] = []
    for root in roots:
        path = root / "config.yaml"
        try:
            merged.update(_read_servers(path))
        except MCPConfigError as exc:
            errors.append(exc)

    entries: dict[str, MCPServerConfig | MCPConfigError] = {}
    for name, value in merged.items():
        if not isinstance(name, str) or not name.strip():
            errors.append(MCPConfigError(f"Invalid MCP server name {name!r}: expected a string."))
            continue
        try:
            entries[name] = _validate_server(value)
        except MCPConfigError as exc:
            entries[name] = exc
    return entries, tuple(errors)


def _read_servers(path: Path) -> dict[Any, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except yaml.YAMLError as exc:
        # Parser excerpts can contain credentials from the YAML source.
        mark = getattr(exc, "problem_mark", None)
        location = f" at line {mark.line + 1}" if mark is not None else ""
        raise MCPConfigError(f"Invalid MCP configuration {path}: invalid YAML{location}.") from exc
    except (OSError, UnicodeError, RecursionError) as exc:
        raise MCPConfigError(f"Could not read MCP configuration {path}: {exc}") from exc

    if data is None:
        return {}
    if not isinstance(data, dict) or not isinstance(servers := data.get("mcp_servers", {}), dict):
        raise MCPConfigError(f"Invalid MCP configuration {path}: expected a mapping.")
    return servers


def _validate_server(value: Any) -> MCPServerConfig:
    if not isinstance(value, dict):
        raise MCPConfigError("MCP server configuration must be a mapping.")
    if "url" in value and "command" not in value:
        raise MCPConfigError(
            "Streamable HTTP transport ('url') is not supported in v7.0; "
            "only 'stdio' ('command') is supported."
        )
    try:
        return MCPServerConfig.model_validate(value)
    except ValidationError as exc:
        raise MCPConfigError(f"Invalid MCP server configuration: {exc}") from exc


def resolve_server_config(
    config: MCPServerConfig, cwd: Path, environ: Mapping[str, str]
) -> ResolvedMCPServerConfig:
    """Expand configured values and inherit the environment without implicit LLM keys."""

    def replace(match: re.Match[str]) -> str:
        name = match[1]
        if name not in environ:
            raise MCPConfigError(f"Missing required environment variable: {name}")
        return environ[name]

    env = {key: value for key, value in environ.items() if key not in _LLM_CREDENTIALS}
    env.update({key: _ENV_REFERENCE.sub(replace, value) for key, value in config.env.items()})
    return ResolvedMCPServerConfig(
        command=config.command,
        args=tuple(_ENV_REFERENCE.sub(replace, arg) for arg in config.args),
        cwd=cwd / config.cwd if config.cwd is not None else cwd,
        env=env,
    )
