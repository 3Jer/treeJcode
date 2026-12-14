"""Local inspection of the agent catalog and session tasks."""

from treejcode.commands.models import Command, CommandContext
from treejcode.multiagent.models import AgentDefinition, AgentLoadWarning

_USAGE = "/agents [list|show <name>|tasks|reload]"


def _summary(agent: AgentDefinition) -> str:
    fields = [agent.name, f"[{agent.source}]"]
    if agent.read_only:
        fields.append("[read-only]")
    if agent.background:
        fields.append("[background]")
    fields.extend(
        [
            f"model={agent.model or 'inherit'}",
            f"permissionMode={agent.permission_mode or 'inherit'}",
        ]
    )
    if agent.overridden_from:
        fields.append(f"overridden_from={' → '.join(agent.overridden_from)}")
    return " ".join(fields) + " — " + agent.description


def _details(agent: AgentDefinition) -> list[str]:
    return [
        _summary(agent),
        f"source_path: {agent.source_path or '—'}",
        f"tools: {', '.join(agent.tools) if agent.tools is not None else '*'}",
        f"disallowedTools: {', '.join(agent.disallowed_tools) or '—'}",
        f"maxTurns: {agent.max_turns or 'default'}",
        f"readOnly: {agent.read_only}  background: {agent.background}",
        "System prompt",
        agent.system_prompt[:1500] + ("…" if len(agent.system_prompt) > 1500 else ""),
    ]


def _warnings(warnings: tuple[AgentLoadWarning, ...]) -> list[str]:
    return [f"⚠ [{w.source}] {w.path} {w.agent_name or ''} — {w.reason}" for w in warnings]


async def agents_command(ctx: CommandContext) -> None:
    manager = ctx.agent.subagent_manager
    if manager is None:
        ctx.ui.add_system_message("Agents: disabled")
        return
    args = ctx.raw_args.split()
    if args != ["reload"]:
        await manager.initialize()
    match args:
        case [] | ["list"]:
            lines = [
                "Agents: enabled",
                *map(_summary, manager.list_definitions()),
                *_warnings(manager.warnings()),
            ]
        case ["show", name]:
            agent = manager.get_definition(name)
            if not agent:
                ctx.ui.add_system_message(f"未找到子 Agent {name}。", level="warning")
                return
            lines = _details(agent)
        case ["reload"]:
            result = await manager.reload()
            lines = [
                f"已重新加载 {len(result.definitions)} 个子 Agent。",
                *_warnings(result.warnings),
            ]
        case ["tasks"]:
            lines = [
                f"{r.task_id} {r.agent_type} [{r.status}] background={r.background} "
                f"iterations={r.iterations} tokens={r.usage.total_tokens} — {r.description}"
                for r in reversed(manager.list_records())
            ] or ["暂无子 Agent 任务。"]
        case _:
            lines = [f"用法：{_USAGE}"]
    ctx.ui.add_system_message("\n".join(lines))


COMMANDS = (
    Command("agents", "列出、查看、管理子 Agent 与后台任务", "local", agents_command, usage=_USAGE),
)
