import asyncio
import json
import os

import pytest

from treejcode.config import SecurityConfig, WorktreeConfig
from treejcode.worktree import WorktreeError


def manager(root, **kwargs):
    from treejcode.worktree import WorktreeManager

    return WorktreeManager(root, SecurityConfig(), WorktreeConfig(**kwargs))


async def test_manager(git_repo, monkeypatch):
    root, git = git_repo
    m = manager(root)
    assert not await manager(root.parent).is_available()
    assert not await manager(root, enabled=False).is_available()
    (root / "vendor").mkdir()
    wt = await m.create_worktree("team/alice")
    assert wt.path == root / ".treejcode/worktrees/team+alice"
    assert wt.symlinked_targets == (root / "vendor",)
    (root / "TREEJCODE.local.md").touch()
    with monkeypatch.context() as patch:
        patch.setattr(asyncio, "create_subprocess_exec", None)
        assert await m.create_worktree(wt.name) == wt
        assert not (wt.path / "TREEJCODE.local.md").exists()
    other = await manager(wt.path).create_worktree("other")
    assert other.path.parent == wt.path.parent
    assert [w.name for w in await manager(root).list_worktrees()] == ["other", "team/alice"]
    await m.enter_worktree("other", session_id="sid")
    _, session = await m.enter_worktree(wt.name, session_id="sid", original_cwd=other.path)
    assert session.original_cwd == str(root)
    state = root / ".treejcode/worktree_session.json"
    assert json.loads(state.read_text())["worktree_path"] == str(wt.path)
    assert await manager(root).restore_session_worktree("different") == (None, None)
    restored, notice = await manager(root).restore_session_worktree("sid")
    assert restored.symlinked_targets == (root / "vendor",) and "Resumed" in notice
    with pytest.raises(WorktreeError):
        await m.remove_worktree(wt.name, discard_changes=True)
    (wt.path / "new").touch()
    with pytest.raises(WorktreeError, match="--discard"):
        await m.exit_worktree(action="remove")
    assert m.current_session == session
    cwd, result = await m.exit_worktree(action="remove", discard_changes=True)
    assert cwd == root and not result.kept and not wt.path.exists()
    assert json.loads(state.read_text()) is None
    await m.enter_worktree("other", session_id="sid")
    await git(root, "worktree", "remove", "--force", str(other.path))
    restored, notice = await manager(root).restore_session_worktree("sid")
    assert restored is None and "no longer" in notice and json.loads(state.read_text()) is None


async def test_guards(git_repo, monkeypatch):
    root, git = git_repo
    m = manager(root)
    wt = await m.create_worktree("feature")
    await git(wt.path, "commit", "--allow-empty", "-m", "unique")
    with pytest.raises(WorktreeError, match="--discard"):
        await manager(root).remove_worktree("feature")
    await git(wt.path, "switch", "-c", "another")
    with pytest.raises(WorktreeError):
        await m.remove_worktree("feature", discard_changes=True)
    (wt.path.parent / "escape").symlink_to(root)
    with pytest.raises(WorktreeError):
        await m.create_worktree("escape")
    clean = await m.create_ephemeral_worktree()
    with pytest.raises(WorktreeError):
        await m.remove_worktree(clean.name, discard_changes=True)
    assert not (await m.auto_cleanup(clean.name)).kept and not clean.path.exists()
    for change in ["dirty", "commit", "failure"]:
        wt = await m.create_ephemeral_worktree()
        if change == "dirty":
            (wt.path / "x").touch()
        elif change == "commit":
            await git(wt.path, "commit", "--allow-empty", "-m", "unique ephemeral commit")
        else:
            monkeypatch.setenv("PATH", "")
        result = await m.auto_cleanup(wt.name)
        assert result.kept and result.path == wt.path and wt.path.exists()
        with pytest.raises(WorktreeError):
            await m.remove_worktree(wt.name)


async def test_stale(git_repo):
    root, git = git_repo
    m = manager(root)
    for name in [
        "manual",
        "agent-aaaaaa",
        "wf_dead",
        "agent-123456",
        "wf_abc",
        "wf_bcd",
        "wf_cde",
        "wf_def",
    ]:
        wt = await m.create_worktree(name, ephemeral=name not in ["manual", "agent-aaaaaa"])
        if name == "wf_abc":
            (wt.path / "x").touch()
        if name == "wf_bcd":
            await git(wt.path, "commit", "--allow-empty", "-m", "unique")
        if name != "wf_cde":
            os.utime(wt.path, (1, 1))
    m = manager(root)
    await m.enter_worktree("wf_def", session_id="sid")
    occupied = await m.create_ephemeral_worktree()
    os.utime(occupied.path, (1, 1))
    report = await m.cleanup_stale_worktrees()
    assert set(report.removed) == {"wf_dead", "agent-123456"}
    assert occupied.path.exists()
    assert len(await m.list_worktrees()) == 7


async def test_session_file(git_repo):
    from treejcode.worktree.session_store import load_worktree_session, save_worktree_session

    root, _ = git_repo
    sec = SecurityConfig()
    await save_worktree_session(root, sec, None)
    state = root / ".treejcode/worktree_session.json"
    state.write_text('{"bad":1}')
    assert await load_worktree_session(root, sec) is None
    state.unlink()
    state.symlink_to(root / "shared")
    with pytest.raises(WorktreeError):
        await save_worktree_session(root, sec, None)
    assert (root / "shared").read_text() == "initial"


async def test_checkout_hook_commit_is_not_the_auto_cleanup_base(git_repo):
    root, git = git_repo
    hook = root / ".git/hooks/post-checkout"
    hook.write_text("#!/bin/sh\ngit commit --allow-empty -m created-by-hook\n")
    hook.chmod(0o700)
    base = await git(root, "rev-parse", "HEAD")
    m = manager(root)
    wt = await m.create_ephemeral_worktree()
    assert wt.head_commit != base
    assert (await m.auto_cleanup(wt.name)).kept and wt.base_commit == base


async def test_auto_cleanup_without_original_base_retains_unique_commits(git_repo):
    root, git = git_repo
    m = manager(root)
    wt = await m.create_ephemeral_worktree()
    await git(wt.path, "commit", "--allow-empty", "-m", "retain after restart")
    m.release_occupancy(wt.name)
    fresh = manager(root)
    await fresh.list_worktrees()
    assert (await fresh.auto_cleanup(wt.name)).kept
    assert wt.path.exists()


async def test_manual_removal_failure_does_not_strand_active_session(git_repo):
    root, _ = git_repo
    m = manager(root)
    wt = await m.create_worktree("demo")
    await m.enter_worktree("demo", session_id="s")
    state = root / ".treejcode/worktree_session.json"
    state.unlink()
    state.symlink_to(root / "shared")
    with pytest.raises(WorktreeError):
        await m.exit_worktree(action="remove")
    assert m.current_session and wt.path.exists()


async def test_managed_cleanup_does_not_remove_another_sessions_workspace(git_repo):
    root, _ = git_repo
    m = manager(root)
    wt = await m.create_ephemeral_worktree()
    m.release_occupancy(wt.name)
    await m.enter_worktree(wt.name, session_id="active")
    os.utime(wt.path, (1, 1))
    fresh = manager(root)
    assert not (await fresh.cleanup_stale_worktrees()).removed
    assert wt.path.exists()


async def test_unmanaged_checkout_matching_ephemeral_name_is_not_disposable(git_repo):
    root, git = git_repo
    path = root / ".treejcode/worktrees/agent-aaaaaa"
    await git(root, "worktree", "add", "-b", "worktree-agent-aaaaaa", str(path))
    os.utime(path, (1, 1))
    assert not (await manager(root).cleanup_stale_worktrees()).removed
    assert path.exists()


async def test_restore_original_cwd_by_repository_identity(git_repo):
    root, git = git_repo
    other = root.parent / "outside"
    await git(root, "worktree", "add", "-b", "outside", str(other))
    m = manager(other)
    wt = await m.create_worktree("demo")
    await m.enter_worktree(wt.name, session_id="id")
    restored, _ = await manager(other).restore_session_worktree("id")
    assert restored and restored.path == wt.path
    nested = root / "unrelated"
    nested.mkdir()
    await git(nested, "init")
    state = root / ".treejcode/worktree_session.json"
    state.write_text(json.dumps(dict(json.loads(state.read_text()), original_cwd=str(nested))))
    restored, _ = await manager(root).restore_session_worktree("id")
    assert restored is None


async def test_ephemeral_collision_retries_and_named_stale_is_not_occupied(git_repo, monkeypatch):
    root, _ = git_repo
    m = manager(root)
    taken = root / ".treejcode/worktrees/agent-aaaaaa"
    taken.mkdir(parents=True)
    (taken / "important").touch()
    slugs = iter(["agent-aaaaaa", "agent-bbbbbb"])
    monkeypatch.setattr("treejcode.worktree.manager.generate_agent_slug", lambda: next(slugs))
    active = await m.create_ephemeral_worktree()
    assert active.name == "agent-bbbbbb" and (taken / "important").exists()
    old = await m.create_worktree("wf_01abcd", ephemeral=True)
    os.utime(old.path, (1, 1))
    assert (await m.cleanup_stale_worktrees()).removed == (old.name,)


async def test_exit_does_not_dirty_primary_repository(git_repo):
    root, git = git_repo
    m = manager(root)
    wt = await m.create_worktree("demo")
    await m.enter_worktree(wt.name, session_id="sid")
    await m.exit_worktree()
    assert not await git(root, "status", "--porcelain=v1", "-uall")
