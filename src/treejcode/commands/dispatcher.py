from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from treejcode.commands.models import Command, CommandContext, ParsedCommand, UIController
from treejcode.commands.registry import CommandRegistry

if TYPE_CHECKING:
    from treejcode.core.agent_loop import AgentLoop


def format_command_list(registry: CommandRegistry) -> str:
    rows = [
        (
            ", ".join(f"/{key}" for key in (cmd.name, *cmd.aliases))
            + (" [skill]" if cmd.source == "skill" else ""),
            cmd.description,
        )
        for cmd in registry.list_commands()
    ]
    width = max((len(name) for name, _ in rows), default=0)
    lines = [f"  {name:<{width}}  {description}" for name, description in rows]
    return "\n".join(["可用命令：", *lines, "", "输入 /help <命令> 查看详细说明。"])


class CommandDispatcher:
    def __init__(self, registry: CommandRegistry) -> None:
        self.registry = registry

    def resolve(self, parsed: ParsedCommand) -> Command | None:
        return self.registry.find(parsed.name)

    async def dispatch(
        self,
        parsed: ParsedCommand,
        *,
        agent: AgentLoop,
        ui: UIController,
        cancel_event: asyncio.Event | None = None,
    ) -> Command | None:
        if not parsed.name:
            ui.add_system_message(format_command_list(self.registry))
            return None
        cmd = self.resolve(parsed)
        if cmd is None:
            ui.add_system_message(
                f"未知命令: /{parsed.name}。输入 /help 查看可用命令", level="warning"
            )
            return None
        if not parsed.args and cmd.arg_prompt:
            ui.add_system_message(cmd.arg_prompt)
            return cmd
        ctx = CommandContext(cmd.name, parsed.args, agent, self.registry, ui, cancel_event)
        try:
            await cmd.handler(ctx)
        except Exception as exc:
            ui.add_system_message(f"命令 /{cmd.name} 执行失败: {exc}", level="error")
        return cmd
