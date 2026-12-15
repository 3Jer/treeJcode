from treejcode.commands.dispatcher import format_command_list
from treejcode.commands.models import Command, CommandContext
from treejcode.core.compaction import CompactionResult
from treejcode.core.events import CompactionCompleteEvent
from treejcode.security.models import SandboxStatus


async def help_command(ctx: CommandContext) -> None:
    if not ctx.raw_args:
        ctx.ui.add_system_message(format_command_list(ctx.registry))
        return
    cmd = ctx.registry.find(ctx.raw_args)
    if cmd is None:
        target = ctx.raw_args.removeprefix("/").lower()
        ctx.ui.add_system_message(f"未知命令: /{target}。输入 /help 查看可用命令", level="warning")
        return
    lines = [f"/{cmd.name}"]
    if cmd.aliases:
        lines.append("别名：" + ", ".join(f"/{a}" for a in cmd.aliases))
    lines.extend([f"类型：{cmd.type}", f"用法：{cmd.usage or '/' + cmd.name}", cmd.description])
    if cmd.details:
        lines.append(cmd.details)
    ctx.ui.add_system_message("\n".join(lines))


def format_sandbox(status: SandboxStatus) -> str:
    bwrap = "available" if status.bwrap_available else "unavailable"
    seccomp = "active" if status.seccomp_active else "inactive"
    network = "allowed" if status.network_allowed else "blocked"
    return (
        f"Sandbox configured: {status.configured_mode}, "
        f"effective: {status.effective_mode}, bwrap: {bwrap}, "
        f"seccomp: {seccomp}, network: {network}."
    )


async def status_command(ctx: CommandContext) -> None:
    s = await ctx.agent.get_status_snapshot()
    usage = s.total_usage
    paused = " [Compact paused]" if s.compaction_circuit_open else ""
    memory = s.memory_count if s.memory_count is not None else "unavailable"
    session = "persisted" if s.session_persisted else "ephemeral"
    lines = [
        f"Mode: {s.mode}",
        format_sandbox(s.sandbox_status),
        f"Model: {s.provider} / {s.model}",
        f"Tokens: {usage.input_tokens} in / {usage.output_tokens} out / {usage.total_tokens} total",
        f"Context: {s.estimated_context_tokens:,} / {s.context_window_tokens:,} "
        f"({s.estimated_context_tokens / s.context_window_tokens:.0%}){paused}",
        f"Tools: {s.enabled_tools_count} enabled / {s.registered_tools_count} registered",
        f"Skills: {s.skills_count}",
        f"Hooks: {s.hooks_count}",
        f"Agents: {s.agents_count} | Running: {s.running_subagents_count}",
    ]
    if s.team_summary:
        lines.append(s.team_summary)
    if s.active_worktree_name:
        lines.append(f"Worktree: {s.active_worktree_name} ({s.active_worktree_branch})")
    if s.mcp_servers:
        lines.append("MCP: " + ", ".join(f"{m.name} ({m.state})" for m in s.mcp_servers))
    lines.extend(
        [
            f"Messages: {s.message_count} | Memory: {memory}",
            f"Working Directory: {s.cwd}",
            f"Session: {s.session_id} ({session})",
        ]
    )
    ctx.ui.add_system_message("\n".join(lines))


def format_compaction(result: CompactionResult | CompactionCompleteEvent) -> str:
    return (
        f"[Context compacted ({result.trigger}/{result.strategy}): "
        f"{result.tokens_before:,} → {result.tokens_after:,} est. tokens | "
        f"{result.messages_before} → {result.messages_after} msgs | "
        f"{len(result.reinjected_files)} files re-injected]"
    )


async def compact_command(ctx: CommandContext) -> None:
    try:
        result = await ctx.agent.compact(
            instructions=ctx.raw_args or None, cancel_event=ctx.cancel_event
        )
        if result.status == "completed":
            ctx.ui.add_system_message(format_compaction(result))
        elif result.status == "skipped":
            ctx.ui.add_system_message("无需压缩上下文（当前消息不足或无可压缩历史）。")
        else:
            ctx.ui.add_system_message(f"上下文压缩失败: {result.reason}", level="warning")
    finally:
        ctx.ui.refresh_status()


async def new_session(ctx: CommandContext) -> None:
    session_id = await ctx.agent.new_session()
    await ctx.ui.clear_transcript()
    ctx.ui.refresh_status()
    if ctx.command_name == "clear":
        ctx.ui.add_system_message(f"已清空对话并开启新会话 ({session_id})。")
    else:
        ctx.ui.add_system_message(f"已创建新会话: {session_id}")


COMMANDS = (
    Command(
        "help", "显示帮助信息", "local", help_command, aliases=("h", "?"), usage="/help [command]"
    ),
    Command("status", "查看当前运行状态", "local", status_command, usage="/status"),
    Command(
        "compact",
        "压缩上下文",
        "local",
        compact_command,
        aliases=("c",),
        usage="/compact [focus]",
        details="可指定摘要应保留的重点。按 Esc 取消压缩。",
        cancellable=True,
    ),
    Command("clear", "清空对话并新建会话", "local-ui", new_session, usage="/clear"),
)
