"""Bound all inheritance to the primary repository and the new checkout."""

import asyncio
import shutil
from fnmatch import fnmatchcase
from pathlib import Path

from treejcode._disk import check_directory, finish_io, is_private_file
from treejcode.config import SecurityConfig, WorktreeConfig

from .git_ops import GitError, _run_git
from .models import RepoAnchor, WorktreeError


def _copy(root: Path, path: Path, relative: Path, limit: int) -> bool:
    src = root / relative
    dest = path / relative
    if (
        not src.resolve().is_relative_to(root)
        or not is_private_file(src)
        or src.stat().st_size > limit
        or dest.is_symlink()
        or dest.exists()
        or dest.resolve() != dest
        or not dest.is_relative_to(path)
    ):
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    return True


def dependency_targets(
    root: Path, path: Path, config: WorktreeConfig, *, create: bool = False
) -> tuple[Path, ...]:
    targets = []
    for entry in config.symlink_directories:
        rel = Path(entry)
        if not rel.parts or rel.is_absolute() or ".." in rel.parts or rel.parts[0] == ".git":
            continue
        source = (root / rel).resolve()
        dest = path / rel
        if (
            not source.is_relative_to(root)
            or source == root
            or not source.is_dir()
            or source.is_relative_to(root / ".git")
            or dest.parent.resolve() != dest.parent
        ):
            continue
        if create and not dest.is_symlink() and not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.symlink_to(source, target_is_directory=True)
        if dest.is_symlink() and dest.resolve() == source:
            targets.append(source)
    return tuple(targets)


def _local_setup(anchor: RepoAnchor, path: Path, project: str, config: WorktreeConfig) -> list[str]:
    root = anchor.repo_root
    check_directory(root, path)
    for rel in ("permissions.local.json", "config.local.yaml", "config.local.yml"):
        _copy(root, path, Path(project) / rel, config.max_copy_file_bytes)
    _copy(root, path, Path("TREEJCODE.local.md"), config.max_copy_file_bytes)
    exclude = anchor.git_common_dir / "info" / "exclude"
    check_directory(root, exclude.parent)
    exclude.parent.mkdir(exist_ok=True)
    if exclude.is_symlink() or (exclude.exists() and not is_private_file(exclude)):
        raise WorktreeError("Unsafe Git exclude file")
    line = f"{project}/{config.worktree_dir_name}/"
    contents = exclude.read_text() if exclude.exists() else ""
    existing = set(contents.splitlines())
    missing = [p for p in (line, f"{project}/worktree_session.json") if p not in existing]
    if missing:
        with exclude.open("a") as stream:
            if contents and not contents.endswith("\n"):
                stream.write("\n")
            stream.writelines(p + "\n" for p in missing)
    patterns = list(config.copy_ignored_files)
    include = root / ".worktreeinclude"
    if is_private_file(include):
        patterns.extend(
            p
            for line in include.read_text().splitlines()
            if (p := line.strip()) and not p.startswith("#")
        )
    return patterns


def _hooks(root: Path, setting: str) -> Path | None:
    hooks = (root / (setting or ".husky")).resolve()
    if hooks.is_relative_to(root) and (setting or hooks.is_dir()):
        return hooks
    return None


async def perform_post_creation_setup(
    anchor: RepoAnchor, wt_path: Path, security_config: SecurityConfig, config: WorktreeConfig
) -> tuple[Path, ...]:
    root = anchor.repo_root
    timeout = config.git_timeout_seconds
    project = security_config.project_config_dir_name
    patterns = await finish_io(lambda: _local_setup(anchor, wt_path, project, config))
    try:
        setting = await _run_git(
            root, "config", "--local", "--get", "core.hooksPath", timeout=timeout
        )
    except GitError as exc:
        if exc.code != 1:
            raise
        setting = ""
    hooks = await asyncio.to_thread(_hooks, root, setting)
    if hooks:
        await _run_git(root, "config", "extensions.worktreeConfig", "true", timeout=timeout)
        await _run_git(
            wt_path, "config", "--worktree", "core.hooksPath", str(hooks), timeout=timeout
        )
    targets = await finish_io(lambda: dependency_targets(root, wt_path, config, create=True))
    if patterns and config.max_copy_files:
        ignored = await _run_git(
            root,
            "ls-files",
            "-z",
            "--others",
            "--ignored",
            "--exclude-standard",
            "--",
            ":(exclude)" + project + "/",
            timeout=timeout,
        )

        def copy_matches() -> None:
            count = 0
            for name in ignored.split("\0"):
                if not name or name.split("/", 1)[0] in {project, ".treejcode", ".git"}:
                    continue
                if any(fnmatchcase(name, p) for p in patterns):
                    count += _copy(root, wt_path, Path(name), config.max_copy_file_bytes)
                    if count >= config.max_copy_files:
                        break

        await finish_io(copy_matches)
    return targets
