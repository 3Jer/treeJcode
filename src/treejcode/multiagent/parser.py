"""Parse one bounded Markdown definition without executing YAML extensions."""

import re
from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from pydantic.alias_generators import to_camel

from treejcode.config import SubAgentConfig
from treejcode.security.models import PermissionMode

from .models import AgentDefinition, AgentSource, SubAgentError

MAX_FILE_BYTES = 1 << 20
AGENT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$", re.ASCII)
_Nonempty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class _Header(BaseModel):
    model_config = ConfigDict(
        strict=True,
        extra="forbid",
        alias_generator=to_camel,
        populate_by_name=True,
        hide_input_in_errors=True,
    )
    name: _Nonempty
    description: _Nonempty = Field(alias="whenToUse")
    tools: list[_Nonempty] | None = None
    disallowed_tools: list[_Nonempty] = Field(default_factory=list)
    model: _Nonempty | None = None
    permission_mode: PermissionMode | None = None
    max_turns: int | None = Field(default=None, ge=1)
    background: bool = False
    read_only: bool = False


def parse_agent(
    text: str, *, source: AgentSource, config: SubAgentConfig, source_path: Path | None = None
) -> AgentDefinition:
    if len(text.encode()) > MAX_FILE_BYTES:
        raise SubAgentError("Agent file exceeds 1 MiB.")
    parts = re.split(r"^---[ \t]*\r?$", text, maxsplit=2, flags=re.MULTILINE)
    if len(parts) != 3 or parts[0]:
        raise SubAgentError("Expected YAML frontmatter delimited by --- lines.")
    body = parts[2].strip()
    if not body or len(body.encode()) > config.max_body_bytes:
        raise SubAgentError("Empty or oversized agent body.")
    try:
        raw = yaml.safe_load(parts[1])
        if isinstance(raw, dict) and raw.pop("isolation", None) not in (None, ""):
            raise SubAgentError(
                "Field 'isolation' (Git Worktree) is not supported in v13.0; scheduled for v14.0."
            )
        header = _Header.model_validate(raw)
    except (yaml.YAMLError, ValueError, RecursionError) as exc:
        raise SubAgentError(f"Invalid agent frontmatter: {exc}") from exc
    if not AGENT_NAME_RE.fullmatch(header.name):
        raise SubAgentError("Invalid agent name.")
    if source == "project" and header.permission_mode == "bypassPermissions":
        raise SubAgentError("Project agents cannot use bypassPermissions.")
    return AgentDefinition(
        name=header.name,
        source=source,
        source_path=source_path,
        description=" ".join(header.description.split())[: config.max_description_chars],
        system_prompt=body,
        tools=None if header.tools is None else tuple(header.tools),
        disallowed_tools=tuple(header.disallowed_tools),
        model=header.model,
        permission_mode=header.permission_mode,
        max_turns=header.max_turns,
        background=header.background,
        read_only=header.read_only,
    )
