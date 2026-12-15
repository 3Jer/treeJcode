from treejcode.config import SecurityConfig
from treejcode.core import AgentLoop
from treejcode.session.manager import ConversationManager
from treejcode.tools import ToolContext, ToolRegistry


async def test_worktree_command(dispatch, git_repo, client, ui):
    root, _ = git_repo
    agent = AgentLoop(
        client,
        ConversationManager(),
        ToolRegistry(),
        ToolContext(root),
        security_config=SecurityConfig(global_config_dir=root.parent / "global"),
    )

    async def run(cmd):
        return await dispatch(cmd, target=agent)

    assert "worktree-demo" in await run("/wt create demo main")
    await run("/worktree enter demo")
    assert agent.cwd.name == "demo" and "refresh" in ui.actions
    assert "[active]" in await run("/wt list")
    assert "Worktree: demo (worktree-demo)" in await run("/status")
    (agent.cwd / "file").touch()
    assert "--discard" in await run("/worktree exit remove")
    assert agent.cwd.name == "demo"
    await run("/wt exit")
    assert agent.cwd == root
    assert "--discard" in await run("/wt remove demo")
    await run("/wt remove demo --discard")
    assert "demo" not in await run("/worktree")
    assert "removed=0" in await run("/wt cleanup")
    assert "用法" in await run("/wt exit nonsense")
    assert not client.requests
    await agent.aclose()
