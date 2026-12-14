"""Discover definitions off the event loop, recording per-file failures."""

import asyncio
from dataclasses import replace
from pathlib import Path

from treejcode.config import SubAgentConfig
from treejcode.security.models import SecurityConfig
from treejcode.security.path_sandbox import AGENT_DIR_NAME, config_roots

from .builtins import get_builtin_agents
from .models import AgentDiscoveryResult, AgentLoadWarning, AgentSource, SubAgentError
from .parser import MAX_FILE_BYTES, parse_agent


async def discover_agents(
    cwd: Path, security_config: SecurityConfig, config: SubAgentConfig
) -> AgentDiscoveryResult:
    return await asyncio.to_thread(_discover, cwd, security_config, config)


def _discover(cwd: Path, security: SecurityConfig, config: SubAgentConfig) -> AgentDiscoveryResult:
    definitions = {
        a.name.lower(): a
        for a in get_builtin_agents(enable_verification=config.enable_verification_agent)
    }
    warnings = []
    project, user = config_roots(cwd, security)
    tiers: list[tuple[AgentSource, Path]] = [("user", user)]
    if config.allow_project_agents:
        tiers.append(("project", project))
    for source, base in tiers:
        root = base / AGENT_DIR_NAME
        try:
            if not root.exists():
                continue
            resolved = root.resolve(strict=True)
            if not resolved.is_relative_to(base.resolve()) or base.is_symlink():
                raise SubAgentError("Agent directory escapes configuration root.")
            files = sorted(root.iterdir())
        except (OSError, RuntimeError) as exc:
            warnings.append(AgentLoadWarning(root, source, str(exc)))
            continue
        for path in files:
            if path.name.startswith(".") or path.suffix != ".md":
                continue
            try:
                target = path.resolve(strict=True)
                if not target.is_relative_to(resolved) or not target.is_file():
                    raise SubAgentError("Invalid agent file or symlink escape.")
                with target.open("rb") as stream:
                    data = stream.read(MAX_FILE_BYTES + 1)
                agent = parse_agent(data.decode(), source=source, source_path=path, config=config)
            except (OSError, RuntimeError, UnicodeError) as exc:
                warnings.append(AgentLoadWarning(path, source, str(exc)))
                continue
            key = agent.name.lower()
            if old := definitions.get(key):
                if old.source == source:
                    warnings.append(
                        AgentLoadWarning(path, source, "Duplicate agent name", agent.name)
                    )
                    continue
                agent = replace(agent, overridden_from=(old.source, *old.overridden_from))
            definitions[key] = agent
    return AgentDiscoveryResult(definitions, tuple(warnings))
