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


async def test_setup(git_repo):
    from treejcode.config import SecurityConfig, WorktreeConfig
    from treejcode.worktree.git_ops import resolve_repo_anchor
    from treejcode.worktree.setup import perform_post_creation_setup

    root, git = git_repo
    project = root / ".treejcode"
    project.mkdir()
    files = [
        ".treejcode/permissions.local.json",
        ".treejcode/config.local.yaml",
        ".treejcode/config.local.yml",
        "TREEJCODE.local.md",
    ]
    for f in files:
        (root / f).write_text("local")
    (root / ".gitignore").write_text("*.dat\n.env\nnode_modules\n")
    (root / ".worktreeinclude").write_text("# settings\n\na.dat\n")
    (root / "node_modules").mkdir()
    (root / "vendor").symlink_to(root.parent)
    (root / ".husky").mkdir()
    (root / ".env").touch()
    (root / "0.dat").symlink_to(root / ".env")
    for name in ("a", "b", "c", "large"):
        (root / (name + ".dat")).write_text(name * 1000)
    anchor = await resolve_repo_anchor(root, timeout=2)
    cfg = WorktreeConfig(
        copy_ignored_files=("b.dat", "c.dat", "large.dat", "0.dat"),
        max_copy_file_bytes=1024,
        max_copy_files=2,
    )
    for index in range(2):
        path = project / "worktrees" / str(index)
        await git(root, "worktree", "add", "-b", f"worktree-{index}", str(path))
        if index:
            (path / ".treejcode").symlink_to(root.parent)
            await git(root, "config", "core.hooksPath", "other")
        targets = await perform_post_creation_setup(anchor, path, SecurityConfig(), cfg)
        assert targets == (root / "node_modules",)
        assert (path / "node_modules").resolve() == root / "node_modules"
        assert not (path / "vendor").exists()
        assert not (path / ".env").exists()
        assert sorted(f.name for f in path.glob("*.dat")) == ["a.dat", "b.dat"]
        assert not (root.parent / "config.local.yaml").exists()
        if not index:
            assert all((path / f).read_text() == "local" for f in files)
        hooks = root / ("other" if index else ".husky")
        assert await git(path, "config", "--worktree", "--get", "core.hooksPath") == str(hooks)
    assert await git(root, "config", "--local", "--get", "core.hooksPath") == "other"
    assert (root / ".git/info/exclude").read_text().splitlines().count(".treejcode/worktrees/") == 1


async def test_copy_caps_and_escaping_links(git_repo):
    from treejcode.config import SecurityConfig, WorktreeConfig
    from treejcode.worktree import WorktreeManager

    root, _ = git_repo
    for name in ("huge", "valid", "third"):
        (root / name).write_bytes(b"x" * (1025 if name == "huge" else 1024))
    (root / ".gitignore").write_text("huge\nvalid\nthird\n")
    (root / "TREEJCODE.local.md").symlink_to(root.parent / "secret")
    (root.parent / "secret").write_text("private")
    (root / "vendor").symlink_to(root.parent)
    cfg = WorktreeConfig(
        copy_ignored_files=("huge", "valid", "third"), max_copy_files=1, max_copy_file_bytes=1024
    )
    wt = await WorktreeManager(root, SecurityConfig(), cfg).create_worktree("caps")
    assert (wt.path / "third").stat().st_size == 1024
    for name in ("huge", "valid", "TREEJCODE.local.md", "vendor"):
        assert not (wt.path / name).exists()
