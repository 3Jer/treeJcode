from treejcode.commands.builtins import (
    agent_cmds,
    core_cmds,
    hook_cmds,
    mode_cmds,
    skill_cmds,
    state_cmds,
    team_cmds,
    worktree_cmds,
)
from treejcode.commands.registry import CommandRegistry


def create_default_registry() -> CommandRegistry:
    registry = CommandRegistry()
    for group in (
        core_cmds,
        agent_cmds,
        hook_cmds,
        mode_cmds,
        state_cmds,
        skill_cmds,
        team_cmds,
        worktree_cmds,
    ):
        for command in group.COMMANDS:
            registry.register(command)
    return registry
