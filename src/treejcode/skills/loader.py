"""Deterministic, single-level skill discovery and bounded companion listings."""

from collections.abc import Iterator
from dataclasses import replace
from itertools import islice
from pathlib import Path

from treejcode.config import SecurityConfig, SkillConfig
from treejcode.security.path_sandbox import config_roots

from .models import SkillDiscoveryResult, SkillError, SkillLoadWarning, SkillMetadata, SkillSource
from .parser import load_skill_metadata


def _visible(path: Path) -> bool:
    return not path.name.startswith(".") and path.name != "__pycache__"


def _scan(
    root: Path, source: SkillSource, config: SkillConfig, warnings: list[SkillLoadWarning]
) -> dict[str, SkillMetadata]:
    skills: dict[str, SkillMetadata] = {}
    try:
        if not root.is_dir():
            return skills
        root = root.resolve(strict=True)
        entries = sorted(root.iterdir())
    except (OSError, RuntimeError) as exc:
        warnings.append(SkillLoadWarning(root, source, str(exc)))
        return skills
    for entry in entries:
        if not _visible(entry):
            continue
        path = entry
        try:
            directory = entry.is_dir()
            if directory:
                path = entry / "SKILL.md"
                if not path.is_file() and not path.is_symlink():
                    continue
            elif entry.suffix.lower() != ".md" or not (entry.is_file() or entry.is_symlink()):
                continue
            base = entry.resolve(strict=True) if directory else root
            if not base.is_relative_to(root) or not path.resolve(strict=True).is_relative_to(base):
                raise SkillError("Skill entry escapes its root directory.")
            meta = load_skill_metadata(
                path, source, base_dir=base, is_directory=directory, config=config
            )
        except (OSError, RuntimeError, SkillError) as exc:
            warnings.append(SkillLoadWarning(path, source, str(exc)))
            continue
        if previous := skills.get(meta.name):
            if previous.is_directory or not directory:
                meta, previous = previous, meta
            warnings.append(
                SkillLoadWarning(
                    previous.entry_path,
                    source,
                    f"Duplicate skill '{meta.name}' shadowed by {meta.entry_path}.",
                    meta.name,
                )
            )
        skills[meta.name] = meta
    return skills


def discover_skills(
    cwd: Path,
    security_config: SecurityConfig,
    config: SkillConfig,
    *,
    builtin_dir: Path | None = None,
) -> SkillDiscoveryResult:
    project, user = config_roots(cwd, security_config)
    tiers: tuple[tuple[SkillSource, Path], ...] = (
        ("project", project / "skills"),
        ("user", user / "skills"),
        ("builtin", builtin_dir or Path(__file__).resolve().parent / "builtins"),
    )
    skills: dict[str, SkillMetadata] = {}
    warnings: list[SkillLoadWarning] = []
    for source, root in tiers:
        for name, meta in _scan(root, source, config, warnings).items():
            if winner := skills.get(name):
                meta = replace(winner, overridden_from=(*winner.overridden_from, source))
            skills[name] = meta
    return SkillDiscoveryResult(skills, tuple(warnings))


def _resources(directory: Path, base: Path) -> Iterator[str]:
    try:
        entries = sorted(directory.iterdir())
    except OSError:
        return
    for path in entries:
        if not _visible(path) or path.name == "SKILL.md":
            continue
        try:
            if not path.resolve(strict=True).is_relative_to(base):
                continue
            if path.is_dir() and not path.is_symlink():
                yield from _resources(path, base)
            elif path.is_file():
                yield path.relative_to(base).as_posix()
        except (OSError, RuntimeError):
            continue


def list_skill_resources(metadata: SkillMetadata, *, config: SkillConfig) -> tuple[str, ...]:
    if not metadata.is_directory:
        return ()

    return tuple(
        islice(_resources(metadata.base_dir, metadata.base_dir), config.max_resource_files)
    )
