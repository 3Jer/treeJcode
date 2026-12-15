"""Local controls for the current session's team."""

from treejcode.commands.models import Command, CommandContext

_USAGE = "/team [status|tasks|stop <name>|disband [--force]]"


async def team_command(ctx: CommandContext) -> None:
    agent = ctx.agent
    args = ctx.raw_args.split()
    try:
        match args:
            case [] | ["status"]:
                team, members, (done, total) = agent.get_team_status()
                lines = [f"Team: {team.name} · {team.description}", f"Tasks: {done}/{total}"]
                for m in members:
                    lines.append(
                        f"{m.name} ({m.agent_type}) {m.status} "
                        f"wakes={m.wake_count} tokens={m.usage.total_tokens}"
                    )
                    if m.worktree_path:
                        lines.append(f"  {m.worktree_path} ({m.worktree_branch})")
            case ["tasks"]:
                lines = []
                for t, ready in agent.list_team_tasks():
                    flag = ("ready" if ready else "blocked") if t.status == "pending" else "—"
                    lines.append(
                        f"{t.id} {t.status} [{flag}] owner={t.owner or '—'} "
                        f"blocked_by={','.join(t.blocked_by) or '—'} {t.title}"
                    )
                if not lines:
                    lines.append("暂无团队任务。")
            case ["stop", name]:
                lines = [await agent.stop_teammate(name)]
            case ["disband"] | ["disband", "--force"]:
                lines = [await agent.disband_team(force=len(args) == 2)]
            case _:
                lines = [f"用法：{_USAGE}"]
    except RuntimeError as exc:
        ctx.ui.add_system_message(str(exc), level="warning")
    else:
        ctx.ui.add_system_message("\n".join(lines))
    ctx.ui.refresh_status()


COMMANDS = (
    Command("team", "查看团队与任务、停止成员或解散团队", "local", team_command, usage=_USAGE),
)
