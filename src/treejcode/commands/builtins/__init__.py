from treejcode.commands.builtins import core_cmds, mode_cmds, prompt_cmds, state_cmds
from treejcode.commands.registry import CommandRegistry


def create_default_registry() -> CommandRegistry:
    registry = CommandRegistry()
    for group in (core_cmds, mode_cmds, state_cmds, prompt_cmds):
        for command in group.COMMANDS:
            registry.register(command)
    return registry
