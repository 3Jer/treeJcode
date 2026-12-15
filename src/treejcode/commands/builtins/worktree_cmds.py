"""Human-controlled local workspace management."""

from treejcode.commands.models import Command, CommandContext

_USAGE = (
    "/worktree [list|create <name> [base]|enter <name>|exit [keep|remove] [--discard]"
    "|remove <name> [--discard]|cleanup]"
)


async def worktree_command(ctx: CommandContext) -> None:
    agent = ctx.agent
    args = ctx.raw_args.split()
    match args:
        case [] | ["list"]:
            active = agent.active_worktree_session
            lines = [f"当前工作区 {active.worktree_name}" if active else "当前位于主工作区"]
            for wt in await agent.list_worktrees():
                flags = " [active]" if active and active.worktree_name == wt.name else ""
                if wt.is_ephemeral:
                    flags += " [ephemeral]"
                lines.append(f"{wt.name} ({wt.branch}){flags}  {wt.path}")
            message = "\n".join(lines)
        case ["create", name, *base] if len(base) <= 1:
            wt = await agent.create_worktree(name, base_ref=base[0] if base else "HEAD")
            message = f"工作区 {wt.name} ({wt.branch})  {wt.path}"
        case ["enter", name]:
            wt = await agent.enter_worktree(name)
            message = f"已进入 {wt.name} ({wt.branch})  {wt.path}"
        case ["exit"] | ["exit", "keep"] | ["exit", "remove"] | ["exit", "remove", "--discard"]:
            result = await agent.exit_worktree(
                action="remove" if "remove" in args else "keep", discard_changes="--discard" in args
            )
            verb = "保留" if result.kept else "移除"
            message = f"已退出并{verb}工作区 {result.name}，返回 {agent.cwd}"
        case ["remove", name] | ["remove", name, "--discard"]:
            await agent.remove_worktree(name, discard_changes=len(args) == 3)
            message = f"已移除工作区 {name}"
        case ["cleanup"]:
            report = await agent.cleanup_stale_worktrees()
            message = (
                f"scanned={report.scanned} removed={len(report.removed)} "
                f"skipped={len(report.skipped)}"
            )
        case _:
            ctx.ui.add_system_message(f"用法：{_USAGE}", level="warning")
            return
    ctx.ui.add_system_message(message)
    ctx.ui.refresh_status()


COMMANDS = (
    Command(
        "worktree",
        "管理 Git Worktree 隔离工作区",
        "local",
        worktree_command,
        aliases=("wt",),
        usage=_USAGE,
    ),
)
