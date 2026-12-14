from treejcode.commands.builtins.core_cmds import format_sandbox
from treejcode.commands.models import Command, CommandContext
from treejcode.config import AgentMode
from treejcode.security.models import SandboxMode

_PERMISSION_USAGE = (
    "/permission [list|mode <default|acceptEdits|plan|dontAsk|bypassPermissions>|allow <rule>]"
)
_SANDBOX_USAGE = "/sandbox [auto|on|off|status]"
_MODES: tuple[AgentMode, ...] = ("default", "acceptEdits", "plan", "dontAsk", "bypassPermissions")


async def plan_command(ctx: CommandContext) -> None:
    agent, ui = ctx.agent, ctx.ui
    if not ctx.raw_args and agent.mode == "plan":
        restored = agent.exit_plan_mode()
        ui.refresh_status()
        ui.add_system_message(f"已退出 Plan 模式，恢复为 {restored} 模式。")
        return
    entered = agent.enter_plan_mode()
    ui.refresh_status()
    if entered:
        hint = "" if ctx.raw_args else "再次输入 /plan 退出。"
        ui.add_system_message(f"已进入 Plan 模式（只读 + 仅允许写入 {agent.plan_file}）。{hint}")
    if ctx.raw_args:
        ui.send_user_message(ctx.raw_args)


async def permission_command(ctx: CommandContext) -> None:
    agent, ui = ctx.agent, ctx.ui
    parts = ctx.raw_args.split(maxsplit=1)
    sub = parts[0] if parts else "status"
    arg = parts[1] if len(parts) > 1 else ""
    if sub in ("status", "list"):
        rules = await agent.list_permission_rules()
        lines = [f"Mode: {agent.mode} | Sandbox: {agent.sandbox_status.effective_mode}"]
        lines.extend(f"[{r.effect}] {r.rule}" for r in rules)
        if not rules:
            lines.append("(暂无自定义权限规则)")
        ui.add_system_message("\n".join(lines))
    elif sub == "mode" and arg in _MODES:
        agent.set_mode(arg)
        ui.refresh_status()
        if arg == "bypassPermissions":
            ui.add_system_message(
                "已切换到 bypassPermissions 模式，将跳过常规权限审批。", level="warning"
            )
        else:
            ui.add_system_message(f"已切换到 {arg} 模式。")
    elif sub == "allow" and arg:
        try:
            rule = await agent.add_local_allow_rule(arg)
        except ValueError as exc:
            ui.add_system_message(str(exc), level="error")
        else:
            ui.add_system_message(
                f"已保存允许规则 {rule.rule} 到 .treejcode/permissions.local.json。"
            )
    else:
        ui.add_system_message(_PERMISSION_USAGE)


async def sandbox_command(ctx: CommandContext) -> None:
    modes: dict[str, SandboxMode] = {"auto": "auto_allow", "on": "enabled", "off": "off"}
    labels = {"auto_allow": "Auto", "enabled": "On", "off": "Off"}
    argument = ctx.raw_args or "status"
    try:
        if argument == "status":
            ctx.ui.add_system_message(format_sandbox(ctx.agent.sandbox_status))
        elif argument in modes:
            status = await ctx.agent.set_sandbox_mode(modes[argument])
            ctx.ui.add_system_message(f"Sandbox: {labels[status.effective_mode]}.")
        else:
            ctx.ui.add_system_message(_SANDBOX_USAGE)
    except RuntimeError as exc:
        ctx.ui.add_system_message(str(exc), level="error")
    finally:
        ctx.ui.refresh_status()


COMMANDS = (
    Command(
        "plan",
        "切换计划模式或开始规划任务",
        "local-ui",
        plan_command,
        aliases=("p",),
        usage="/plan [task]",
    ),
    Command(
        "permission",
        "查看和管理权限规则",
        "local-ui",
        permission_command,
        aliases=("perm",),
        usage=_PERMISSION_USAGE,
    ),
    Command("sandbox", "查看和切换沙箱模式", "local-ui", sandbox_command, usage=_SANDBOX_USAGE),
)
