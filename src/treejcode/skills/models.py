from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

type SkillSource = Literal["project", "user", "builtin"]
type SkillMode = Literal["inline", "fork"]


class SkillError(ValueError):
    """Raised when a skill file is invalid or cannot be loaded."""


@dataclass(frozen=True, slots=True)
class SkillMetadata:
    name: str
    description: str
    mode: SkillMode
    allowed_tools: tuple[str, ...] | None
    model: str | None
    source: SkillSource
    entry_path: Path
    base_dir: Path
    is_directory: bool
    overridden_from: tuple[SkillSource, ...] = ()


@dataclass(frozen=True, slots=True)
class SkillDocument:
    metadata: SkillMetadata
    body: str
    resources: tuple[str, ...] = ()
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class SkillLoadWarning:
    path: Path
    source: SkillSource
    reason: str
    skill_name: str | None = None


@dataclass(frozen=True, slots=True)
class SkillDiscoveryResult:
    skills: dict[str, SkillMetadata]
    warnings: tuple[SkillLoadWarning, ...]
