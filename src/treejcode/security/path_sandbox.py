"""Canonical file paths, allowed roots, and protected configuration targets."""

import os
import tempfile
from pathlib import Path

from treejcode.security.models import SecurityConfig

FILE_TOOLS = frozenset({"ReadFile", "WriteFile", "EditFile", "Glob", "Grep"})
SEARCH_TOOLS = frozenset({"Glob", "Grep"})
HARD_SENSITIVE_NAMES = (
    "config.json",
    "config.yaml",
    "config.yml",
    "config.local.json",
    "config.local.yaml",
    "config.local.yml",
    "permissions.json",
    "permissions.local.json",
    "permissions.yaml",
    "permissions.local.yaml",
)


SKILL_DIR_NAME = "skills"
AGENT_DIR_NAME = "agents"
PROTECTED_DIR_NAMES = (SKILL_DIR_NAME, AGENT_DIR_NAME)
SENSITIVE_NAMES = (*HARD_SENSITIVE_NAMES, *PROTECTED_DIR_NAMES)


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


def worktree_common_dir(cwd: Path) -> Path | None:
    # Never turn an arbitrary directory named in an untrusted .git file into a writable mount.
    from treejcode.worktree.git_ops import git_directories

    try:
        dirs = git_directories(cwd)
        if dirs:
            directory, common = dirs
            if common.name == ".git" and directory.parent == common / "worktrees":
                backlink = (directory / "gitdir").read_text().strip()
                if (directory / backlink).resolve() == cwd / ".git":
                    return common
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def allowed_roots(cwd: Path, config: SecurityConfig) -> tuple[Path, ...]:
    """Resolve all allowed roots against the explicit workspace."""
    roots = tuple(
        dict.fromkeys(
            resolve_sandbox_path(root, cwd)
            for root in (".", tempfile.gettempdir(), *config.extra_allowed_roots)
        )
    )

    if common := worktree_common_dir(roots[0]):
        # A repository under the system temp directory would otherwise be writable.
        return (
            roots[0],
            *(
                p
                for p in roots[1:]
                if not common.parent.is_relative_to(p) and not p.is_relative_to(common.parent)
            ),
        )
    return roots


def config_roots(cwd: Path, config: SecurityConfig) -> tuple[Path, Path]:
    """Return the project and global configuration locations."""
    global_dir = config.global_config_dir
    if global_dir is None:
        global_dir = Path.home() / ".treejcode"
    return cwd / config.project_config_dir_name, cwd / global_dir.expanduser()


def sensitive_targets(cwd: Path, config: SecurityConfig) -> tuple[Path, ...]:
    """Return both namespaces' protected paths, including missing targets."""
    return tuple(root / name for root in config_roots(cwd, config) for name in SENSITIVE_NAMES)


def _matches_protected_path(
    raw_path: str, resolved: Path, cwd: Path, config: SecurityConfig, names: tuple[str, ...]
) -> bool:
    lexical = Path(os.path.normpath(cwd / os.path.expanduser(raw_path)))
    for root in config_roots(cwd, config):
        canonical_root = resolve_sandbox_path(str(root), cwd)
        for name in names:
            canonical = canonical_root / name
            paths = (root / name, canonical, resolve_sandbox_path(str(canonical), cwd))
            if any(
                candidate == path
                or (name in PROTECTED_DIR_NAMES and candidate.is_relative_to(path))
                for candidate in (lexical, resolved)
                for path in paths
            ):
                return True
    return False


def is_sensitive_target(raw_path: str, resolved: Path, cwd: Path, config: SecurityConfig) -> bool:
    return _matches_protected_path(raw_path, resolved, cwd, config, HARD_SENSITIVE_NAMES)


def is_skill_write_target(raw_path: str, resolved: Path, cwd: Path, config: SecurityConfig) -> bool:
    return _matches_protected_path(raw_path, resolved, cwd, config, (SKILL_DIR_NAME,))


def is_agent_write_target(raw_path: str, resolved: Path, cwd: Path, config: SecurityConfig) -> bool:
    return _matches_protected_path(raw_path, resolved, cwd, config, (AGENT_DIR_NAME,))
