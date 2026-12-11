"""Canonical file paths, allowed roots, and protected configuration targets."""

import os
import tempfile
from pathlib import Path

from treejcode.security.models import SecurityConfig

FILE_TOOLS = frozenset({"ReadFile", "WriteFile", "EditFile", "Glob", "Grep"})
SEARCH_TOOLS = frozenset({"Glob", "Grep"})
SENSITIVE_NAMES = (
    "config.json",
    "config.yaml",
    "config.yml",
    "permissions.json",
    "permissions.local.json",
    "permissions.yaml",
    "permissions.local.yaml",
    "skills",
)


class PathResolutionError(ValueError):
    """A path could not be resolved safely."""


def resolve_sandbox_path(raw_path: str, cwd: Path) -> Path:
    """Resolve existing symlink prefixes before normalizing nonexistent tails."""
    if "\x00" in raw_path:
        raise PathResolutionError("File paths cannot contain NUL bytes.")
    candidate = cwd / os.path.expanduser(raw_path)
    try:
        if hasattr(os.path, "ALLOW_MISSING"):
            return Path(os.path.realpath(candidate, strict=os.path.ALLOW_MISSING))
        resolved = candidate.resolve(strict=False)
        # Python 3.13 can return an unresolved symlink loop in non-strict mode.
        for parent in (resolved, *resolved.parents):
            if parent.is_symlink():
                raise PathResolutionError(f"Unresolved symbolic link: {parent}")
        return resolved
    except (OSError, RuntimeError) as exc:
        raise PathResolutionError(f"Cannot resolve path {raw_path!r}: {exc}") from exc


def allowed_roots(cwd: Path, config: SecurityConfig) -> tuple[Path, ...]:
    """Resolve all allowed roots against the explicit workspace."""
    return tuple(
        dict.fromkeys(
            resolve_sandbox_path(root, cwd)
            for root in (".", tempfile.gettempdir(), *config.extra_allowed_roots)
        )
    )


def config_roots(cwd: Path, config: SecurityConfig) -> tuple[Path, Path]:
    """Return the project and global configuration locations."""
    global_dir = config.global_config_dir
    if global_dir is None:
        global_dir = Path.home() / ".treejcode"
    return cwd / config.project_config_dir_name, cwd / global_dir.expanduser()


def sensitive_targets(cwd: Path, config: SecurityConfig) -> tuple[Path, ...]:
    """Return both namespaces' protected paths, including missing targets."""
    return tuple(root / name for root in config_roots(cwd, config) for name in SENSITIVE_NAMES)


def is_sensitive_target(raw_path: str, resolved: Path, cwd: Path, config: SecurityConfig) -> bool:
    """Protect sensitive path names and the canonical destinations of their links."""
    lexical = Path(os.path.normpath(cwd / os.path.expanduser(raw_path)))
    for root in config_roots(cwd, config):
        canonical_root = resolve_sandbox_path(str(root), cwd)
        for name in SENSITIVE_NAMES:
            paths = (root / name, canonical_root / name)
            if any(
                candidate == path or (name == "skills" and candidate.is_relative_to(path))
                for candidate in (lexical, resolved)
                for path in paths
            ):
                return True
            target = resolve_sandbox_path(str(paths[1]), cwd)
            if resolved == target or (name == "skills" and resolved.is_relative_to(target)):
                return True
    return False
