"""Serialize checkout mutations and retain data whenever its safety is uncertain."""

import asyncio
import time
from dataclasses import replace
from pathlib import Path

from treejcode._disk import check_directory, finish_io
from treejcode.config import SecurityConfig, WorktreeConfig

from .git_ops import (
    create_git_worktree,
    git_directories,
    inspect_worktree_changes,
    read_head,
    remove_git_worktree,
    resolve_head_info,
    resolve_repo_anchor,
)
from .models import (
    ExitWorktreeAction,
    RepoAnchor,
    StaleCleanupReport,
    Worktree,
    WorktreeCleanupResult,
    WorktreeError,
    WorktreeSession,
)
from .session_store import load_worktree_session, save_worktree_session
from .setup import dependency_targets, perform_post_creation_setup
from .slug import branch_name_for_slug, flatten_slug, generate_agent_slug, is_ephemeral_slug


class WorktreeManager:
    def __init__(
        self,
        startup_cwd: Path,
        security_config: SecurityConfig,
        config: WorktreeConfig | None = None,
    ) -> None:
        self._startup_cwd = startup_cwd
        self._security_config = security_config
        self.config = config or WorktreeConfig()
        self._timeout = self.config.git_timeout_seconds
        self._lock = asyncio.Lock()
        self._anchor: RepoAnchor | None = None
        self._active: dict[str, Worktree] = {}
        self._occupied: set[str] = set()
        self._current_session: WorktreeSession | None = None

    @property
    def current_session(self) -> WorktreeSession | None:
        return self._current_session

    @property
    def count(self) -> int:
        return len(self._active)

    async def ensure_repo_anchor(self) -> RepoAnchor:
        if not self.config.enabled:
            raise WorktreeError("Worktree management is disabled.")
        if not self._anchor:
            self._anchor = await resolve_repo_anchor(self._startup_cwd, timeout=self._timeout)
        if not self._anchor:
            raise WorktreeError("Worktrees require a Git repository.")
        return self._anchor

    async def is_available(self) -> bool:
        try:
            anchor = await self.ensure_repo_anchor()
            await resolve_head_info(anchor.repo_root, timeout=self._timeout)
            return True
        except WorktreeError:
            return False

    def _directory(self, anchor: RepoAnchor) -> Path:
        return (
            anchor.repo_root
            / self._security_config.project_config_dir_name
            / self.config.worktree_dir_name
        )

    def _discover(
        self, anchor: RepoAnchor, name: str, *, new: bool = False, ephemeral: bool = False
    ) -> Worktree | None:
        flat = flatten_slug(name)
        path = self._directory(anchor) / flat
        check_directory(anchor.repo_root, path)
        if not path.exists():
            return None
        info = read_head(path, anchor.git_common_dir)
        branch = branch_name_for_slug(name)
        if not info or info[0] != branch:
            raise WorktreeError(f"Invalid worktree or unexpected branch at {path}")
        previous = None if new else self._active.get(name)
        if is_ephemeral_slug(flat):
            # Persist ambiguous manual names outside the working tree, next to HEAD.
            directory, _ = git_directories(path)
            marker = directory / "treejcode-manual"
            if new and not ephemeral:
                marker.touch(exist_ok=False)
            ephemeral = not marker.exists()
        targets = dependency_targets(anchor.repo_root, path, self.config)
        return Worktree(
            name,
            flat,
            path,
            branch,
            previous.base_branch if previous else "HEAD",
            previous.base_commit if previous else info[1],
            info[1],
            previous.created_at_ms if previous else path.stat().st_mtime_ns // 1_000_000,
            ephemeral,
            targets,
        )

    async def _get(self, name: str, *, optional: bool = False) -> Worktree | None:
        anchor = await self.ensure_repo_anchor()
        try:
            wt = await asyncio.to_thread(self._discover, anchor, name)
        except (OSError, ValueError, RuntimeError) as exc:
            raise WorktreeError(str(exc)) from exc
        if wt:
            self._active[name] = wt
        elif not optional:
            raise WorktreeError(f"Worktree not found: {name}")
        return wt

    async def create_worktree(
        self,
        name: str,
        *,
        base_ref: str = "HEAD",
        ephemeral: bool = False,
        allow_resume: bool = True,
    ) -> Worktree:
        flat = flatten_slug(name)
        async with self._lock:
            anchor = await self.ensure_repo_anchor()
            if existing := await self._get(name, optional=True):
                if not allow_resume:
                    raise WorktreeError(f"Worktree already exists: {name}")
                return existing
            path = self._directory(anchor) / flat
            branch = branch_name_for_slug(name)
            base, _ = await resolve_head_info(anchor.repo_root, timeout=self._timeout)
            try:
                await create_git_worktree(
                    anchor.repo_root, path, branch, base_ref, timeout=self._timeout
                )
                wt = await finish_io(
                    lambda: self._discover(anchor, name, new=True, ephemeral=ephemeral)
                )
                if not wt:
                    raise WorktreeError(f"Missing new worktree: {name}")
                targets = await perform_post_creation_setup(
                    anchor, path, self._security_config, self.config
                )
            except (OSError, ValueError) as exc:
                raise WorktreeError(f"Cannot set up {path}: {exc}") from exc
            wt = replace(
                wt, base_branch=base if base_ref == "HEAD" else base_ref, symlinked_targets=targets
            )
            self._active[name] = wt
            if ephemeral:
                self._occupied.add(name)
            return wt

    async def create_ephemeral_worktree(self, *, base_ref: str = "HEAD") -> Worktree:
        for _ in range(10):
            name = generate_agent_slug()
            if name in self._active:
                continue
            try:
                return await self.create_worktree(
                    name, base_ref=base_ref, ephemeral=True, allow_resume=False
                )
            except WorktreeError as exc:
                if "already exists" not in str(exc):
                    raise
        raise WorktreeError("Could not allocate a unique worktree.")

    def release_occupancy(self, name: str) -> None:
        if not self._current_session or self._current_session.worktree_name != name:
            self._occupied.discard(name)

    async def _select(self, session: WorktreeSession | None) -> None:
        anchor = await self.ensure_repo_anchor()
        await save_worktree_session(anchor.repo_root, self._security_config, session)
        if self._current_session:
            self._occupied.discard(self._current_session.worktree_name)
        self._current_session = session
        if session:
            self._occupied.add(session.worktree_name)

    async def enter_worktree(
        self, name: str, *, session_id: str, original_cwd: Path | None = None
    ) -> tuple[Worktree, WorktreeSession]:
        async with self._lock:
            wt = await self._get(name)
            prev = self._current_session
            if name in self._occupied and (not prev or prev.worktree_name != name):
                raise WorktreeError("Worktree is occupied.")
            original = Path(prev.original_cwd) if prev else original_cwd or self._startup_cwd
            _, sha = await resolve_head_info(original, timeout=self._timeout)
            session = WorktreeSession(name, str(wt.path), wt.branch, str(original), sha, session_id)
            await self._select(session)
            return wt, session

    async def _reason(self, wt: Worktree, base: str | None = None) -> str:
        status = await inspect_worktree_changes(
            wt.path,
            branch=wt.branch,
            base_commit=base,
            check_unmerged_globally=not base,
            timeout=self._timeout,
        )
        if status.check_failed:
            return f"Git check failed: {status.error}"
        if status.has_any_changes:
            return (
                f"{status.uncommitted_count} uncommitted, {status.untracked_count} untracked, "
                f"{status.new_commits_count} new commits"
            )
        if base and wt.head_commit != base:
            return "HEAD differs from original base"
        return ""

    async def _delete(self, wt: Worktree) -> WorktreeCleanupResult:
        anchor = await self.ensure_repo_anchor()
        if wt.path == anchor.current_toplevel:
            raise WorktreeError("Cannot remove the startup workspace.")
        await remove_git_worktree(anchor.repo_root, wt.path, wt.branch, timeout=self._timeout)
        self._active.pop(wt.name, None)
        return WorktreeCleanupResult(wt.name, False, reason="clean")

    async def _remove(self, name: str, discard: bool) -> WorktreeCleanupResult:
        wt = await self._get(name)
        if not discard and (reason := await self._reason(wt)):
            raise WorktreeError(f"{reason}. Use --discard to force removal.")
        return await self._delete(wt)

    async def exit_worktree(
        self, *, action: ExitWorktreeAction = "keep", discard_changes: bool = False
    ) -> tuple[Path, WorktreeCleanupResult]:
        async with self._lock:
            s = self._current_session
            if not s:
                raise WorktreeError("Not currently inside a worktree.")
            result = WorktreeCleanupResult(
                s.worktree_name, True, Path(s.worktree_path), s.worktree_branch
            )
            if action == "remove":
                result = await self._remove(s.worktree_name, discard_changes)
            await self._select(None)
            return Path(s.original_cwd), result

    async def remove_worktree(
        self, name: str, *, discard_changes: bool = False
    ) -> WorktreeCleanupResult:
        async with self._lock:
            if name in self._occupied:
                raise WorktreeError(
                    "Worktree occupied. For the active workspace use /worktree exit remove."
                )
            return await self._remove(name, discard_changes)

    async def auto_cleanup(
        self, name: str, *, base_commit: str | None = None
    ) -> WorktreeCleanupResult:
        async with self._lock:
            self.release_occupancy(name)
            wt = self._active.get(name)
            try:
                wt = await self._get(name)
                if name in self._occupied or not wt.is_ephemeral:
                    reason = "occupied or manual"
                elif not (reason := await self._reason(wt, base_commit or wt.base_commit)):
                    return await self._delete(wt)
            except WorktreeError as exc:
                reason = str(exc)
            return WorktreeCleanupResult(
                name, True, wt.path if wt else None, wt.branch if wt else None, reason
            )

    async def _scan(self) -> dict[str, int]:
        anchor = await self.ensure_repo_anchor()

        def scan() -> dict[str, int]:
            directory = self._directory(anchor)
            check_directory(anchor.repo_root, directory)
            if not directory.exists():
                return {}
            return {
                p.name: p.stat().st_mtime_ns // 1_000_000
                for p in sorted(directory.iterdir())
                if not p.is_symlink() and p.is_dir()
            }

        try:
            return await asyncio.to_thread(scan)
        except OSError as exc:
            raise WorktreeError(str(exc)) from exc

    async def list_worktrees(self) -> tuple[Worktree, ...]:
        async with self._lock:
            found = {}
            for flat in await self._scan():
                try:
                    wt = await self._get(flat.replace("+", "/"))
                    found[wt.name] = wt
                except WorktreeError:
                    continue
            self._active = found
            return tuple(found[name] for name in sorted(found))

    async def cleanup_stale_worktrees(
        self, *, stale_days: int | None = None, now_ms: int | None = None
    ) -> StaleCleanupReport:
        days = self.config.stale_days if stale_days is None else stale_days
        cutoff = (now_ms if now_ms is not None else time.time_ns() // 1_000_000) - days * 86400000
        removed = []
        skipped = []
        async with self._lock:
            entries = await self._scan()
            for name, mtime in entries.items():
                if not is_ephemeral_slug(name):
                    reason = "manual"
                elif name in self._occupied:
                    reason = "occupied"
                elif mtime > cutoff:
                    reason = "recent"
                else:
                    try:
                        wt = await self._get(name)
                        if not wt.is_ephemeral:
                            reason = "manual"
                        elif not (reason := await self._reason(wt)):
                            await self._delete(wt)
                            removed.append(name)
                            continue
                    except WorktreeError as exc:
                        reason = str(exc)
                skipped.append((name, reason))
        return StaleCleanupReport(len(entries), tuple(removed), tuple(skipped))

    async def restore_session_worktree(self, session_id: str) -> tuple[Worktree | None, str | None]:
        async with self._lock:
            if not await self.is_available():
                return None, None
            anchor = await self.ensure_repo_anchor()
            s = await load_worktree_session(anchor.repo_root, self._security_config)
            if not s or s.session_id != session_id:
                return None, None
            try:
                wt = await self._get(s.worktree_name)
                original = Path(s.original_cwd)
                if (
                    str(wt.path) == s.worktree_path
                    and wt.branch == s.worktree_branch
                    and original.is_absolute()
                    and await asyncio.to_thread(original.is_dir)
                    and (await asyncio.to_thread(original.resolve)).is_relative_to(anchor.repo_root)
                    and wt.name not in self._occupied
                ):
                    self._current_session = s
                    self._occupied.add(wt.name)
                    return wt, f"Resumed in worktree '{wt.name}' (branch: {wt.branch})."
            except WorktreeError:
                pass
            await self._select(None)
            return None, (
                f"Previous worktree '{s.worktree_name}' is no longer available; "
                "returned to primary workspace."
            )
