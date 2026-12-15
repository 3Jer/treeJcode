import re

import pytest

from treejcode.config import SecurityConfig
from treejcode.worktree import WorktreeError, WorktreeManager
from treejcode.worktree.slug import is_ephemeral_slug


async def test_team_worktree(git_repo, monkeypatch):
    root, git = git_repo
    manager = WorktreeManager(root, SecurityConfig())
    first = await manager.create_team_worktree("ab", "x")
    assert re.fullmatch(r"team/ab/x-[a-f0-9]{4}", first.name)
    assert is_ephemeral_slug(first.flat_slug)
    assert first.branch == "worktree-" + first.name.replace("/", "+")
    with pytest.raises(WorktreeError):
        await manager.remove_worktree(first.name, discard_changes=True)
    names = iter(
        [first.name, "team/ab/x-1234" if not first.name.endswith("1234") else "team/ab/x-5678"]
    )
    monkeypatch.setattr("treejcode.worktree.manager.generate_team_slug", lambda *_: next(names))
    second = await manager.create_team_worktree("ab", "x")
    assert first.path != second.path
    assert not (await manager.auto_cleanup(first.name, base_commit=first.base_commit)).kept
    await git(second.path, "commit", "--allow-empty", "-m", "new")
    assert (await manager.auto_cleanup(second.name, base_commit=second.base_commit)).kept
    assert second.path.exists() and not first.path.exists()
