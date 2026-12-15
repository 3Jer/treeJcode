from dataclasses import dataclass
from pathlib import Path
from typing import Literal

type WorktreeCreator = Literal["manual", "subagent"]
type ExitWorktreeAction = Literal["keep", "remove"]


class WorktreeError(RuntimeError):
    """Invalid slug, non-Git workspace, git failure, or unsafe removal guard."""


@dataclass(frozen=True, slots=True)
class RepoAnchor:
    repo_root: Path  # Primary repository root (parent of git_common_dir for non-bare repos)
    git_common_dir: Path  # Shared .git directory
    current_toplevel: Path  # Current worktree/repo toplevel where startup cwd resides


@dataclass(frozen=True, slots=True)
class Worktree:
    name: str  # Canonical slug (e.g. "my-feature" or "agent-a3f81c" or "team/alice")
    flat_slug: str  # name.replace("/", "+")
    path: Path  # <repo_root>/<project_config_dir>/<worktree_dir_name>/<flat_slug>
    branch: str  # f"worktree-{flat_slug}"
    base_branch: str  # Base branch/ref used when creating (e.g. "main" or "HEAD")
    base_commit: str  # 40-char commit SHA at creation time
    head_commit: str  # Current HEAD commit SHA
    created_at_ms: int
    is_ephemeral: bool = False
    symlinked_targets: tuple[Path, ...] = ()  # Resolved repo_root targets for read_only_roots


@dataclass(frozen=True, slots=True)
class WorktreeSession:
    worktree_name: str
    worktree_path: str  # Serialized absolute path
    worktree_branch: str
    original_cwd: str  # Original cwd before entering
    original_head_commit: str
    session_id: str
    created_by: WorktreeCreator = "manual"


@dataclass(frozen=True, slots=True)
class WorktreeChangeStatus:
    uncommitted_count: int  # Staged + unstaged tracked changes
    untracked_count: int  # Untracked files
    new_commits_count: int  # Commits reachable from HEAD not in base_commit (or unique unmerged)
    check_failed: bool = False  # True => Fail-Closed treat as dirty!
    error: str = ""

    @property
    def has_working_tree_changes(self) -> bool:
        return self.check_failed or self.uncommitted_count > 0 or self.untracked_count > 0

    @property
    def has_any_changes(self) -> bool:
        return self.has_working_tree_changes or self.new_commits_count > 0


@dataclass(frozen=True, slots=True)
class WorktreeCleanupResult:
    name: str
    kept: bool
    path: Path | None = None
    branch: str | None = None
    reason: str = ""


@dataclass(frozen=True, slots=True)
class StaleCleanupReport:
    scanned: int = 0
    removed: tuple[str, ...] = ()
    skipped: tuple[tuple[str, str], ...] = ()  # (dir_name, reason)
