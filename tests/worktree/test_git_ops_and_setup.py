import asyncio

import pytest

from treejcode.worktree import WorktreeError


async def test_git(git_repo, monkeypatch):
    from treejcode.worktree import git_ops as ops

    root, git = git_repo
    nested = root / "sub"
    nested.mkdir()
    assert await ops.resolve_repo_anchor(root.parent, timeout=2) is None
    assert (await ops.resolve_repo_anchor(nested, timeout=2)).repo_root == root
    empty = root.parent / "empty"
    empty.mkdir()
    await git(empty, "init")
    with pytest.raises(WorktreeError, match="initial commit"):
        await ops.resolve_head_info(empty, timeout=2)
    branch, sha = await ops.resolve_head_info(root, timeout=2)
    assert (branch, sha) == ("main", await git(root, "rev-parse", "HEAD"))
    path = root.parent / "space wt"
    branch = "worktree-demo"
    spawn = asyncio.create_subprocess_exec

    async def capture(*args, **kwargs):
        assert kwargs["stdin"] == asyncio.subprocess.DEVNULL
        assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0" and kwargs["env"]["GIT_ASKPASS"] == ""
        return await spawn(*args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(asyncio, "create_subprocess_exec", capture)
        await ops.create_git_worktree(root, path, branch, "HEAD", timeout=2)
    assert (await ops.resolve_repo_anchor(path, timeout=2)).repo_root == root
    for packed in (False, True):
        if packed:
            await git(root, "pack-refs", "--all")
        with monkeypatch.context() as m:
            m.setattr(asyncio, "create_subprocess_exec", None)
            assert await ops.fast_resume_worktree(path) == (branch, sha)
    await git(path, "checkout", "--detach")
    assert await ops.fast_resume_worktree(path) == (None, sha)
    await git(root, "worktree", "remove", str(path))
    with pytest.raises(WorktreeError, match="already exists"):
        await ops.create_git_worktree(root, path, branch, "HEAD", timeout=2)
    with pytest.raises(WorktreeError, match="timed out"):
        await ops._run_git(root, "status", timeout=1e-10)


async def test_git_changes_and_retry(git_repo, monkeypatch):
    from treejcode.worktree import git_ops as ops

    root, git = git_repo
    path = root.parent / "wt"
    branch = "worktree-a"
    await ops.create_git_worktree(root, path, branch, "HEAD", timeout=2)
    base = await git(root, "rev-parse", "HEAD")
    (path / "new").touch()
    (path / "shared").write_text("changed")
    status = await ops.inspect_worktree_changes(path)
    assert (status.uncommitted_count, status.untracked_count) == (1, 1)
    await git(path, "commit", "-am", "unique")
    assert (await ops.inspect_worktree_changes(path, base_commit=base)).new_commits_count == 1
    assert (
        await ops.inspect_worktree_changes(path, check_unmerged_globally=True)
    ).new_commits_count == 1
    assert (await ops.inspect_worktree_changes(path.parent)).check_failed
    run = ops._run_git
    seen = set()

    async def transient(cwd, *args, timeout):
        if args[0] in ("branch", "worktree") and args[0] not in seen:
            seen.add(args[0])
            raise WorktreeError("cannot lock ref")
        return await run(cwd, *args, timeout=timeout)

    monkeypatch.setattr(ops, "_run_git", transient)
    await ops.remove_git_worktree(root, path, branch, timeout=2)
    assert not path.exists() and not await git(root, "branch", "--list", branch)
