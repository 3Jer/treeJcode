import re
import secrets
from datetime import UTC, datetime

from treejcode.commands.builtins.core_cmds import format_compaction, new_session
from treejcode.commands.models import Command, CommandContext
from treejcode.core.events import CompactionCompleteEvent, CompactionFailedEvent, SessionNoticeEvent
from treejcode.memory.store import MemoryEntry, MemoryType
from treejcode.session import InvalidSessionIdError

_SESSION_USAGE = "/session [list|new|resume <id>|delete <id>]"
_MEMORY_USAGE = "/memory [list|show <filename>|add [type] <内容>|delete <filename>|clear]"


def _split(text: str) -> tuple[str, str]:
    parts = text.split(maxsplit=1)
    return (parts[0] if parts else "", parts[1] if len(parts) > 1 else "")


async def _resume_session_flow(ctx: CommandContext, session_id: str) -> None:
    try:
        events = await ctx.agent.resume_session(session_id)
    except (InvalidSessionIdError, FileNotFoundError, RuntimeError) as exc:
        ctx.ui.add_system_message(str(exc), level="warning")
        return
    await ctx.ui.sync_transcript()
    for event in events:
        if isinstance(event, SessionNoticeEvent):
            ctx.ui.add_system_message(event.message, level=event.level)
        elif isinstance(event, CompactionCompleteEvent):
            ctx.ui.add_system_message(format_compaction(event))
        elif isinstance(event, CompactionFailedEvent):
            ctx.ui.add_system_message(f"上下文压缩失败: {event.reason}", level="warning")
    ctx.ui.refresh_status()
    count = len(ctx.agent.conversation.messages)
    ctx.ui.add_system_message(f"已恢复会话: {session_id}（共 {count} 条消息）。")


async def resume_command(ctx: CommandContext) -> None:
    await _resume_session_flow(ctx, ctx.raw_args.strip())


async def session_command(ctx: CommandContext) -> None:
    agent, ui = ctx.agent, ctx.ui
    sub, arg = _split(ctx.raw_args)
    if sub in ("", "info"):
        status = await agent.get_status_snapshot()
        persistence = "enabled" if agent.session_persistence_enabled else "disabled"
        lines = [
            f"Session: {status.session_id}",
            f"Persistence: {persistence}",
            f"Messages: {status.message_count}",
        ]
        if status.session_path:
            lines.append(f"File: {status.session_path}")
        ui.add_system_message("\n".join(lines))
    elif sub == "list":
        rows = await agent.list_sessions()
        if not rows:
            ui.add_system_message("暂无已保存会话。")
            return
        lines = ["  Session ID            Last active (UTC)    Messages  Preview"]
        for row in rows:
            mark = "*" if row.session_id == agent.session_id else " "
            stamp = datetime.fromtimestamp(row.last_active_ms / 1000, UTC)
            lines.append(
                f"{mark} {row.session_id}  {stamp:%Y-%m-%d %H:%M:%S}  "
                f"{row.message_count:>8}  {row.preview}"
            )
        ui.add_system_message("\n".join(lines))
    elif sub == "new":
        await new_session(ctx)
    elif sub in ("resume", "delete") and not arg:
        ui.add_system_message(f"用法：/session {sub} <session_id>")
    elif sub == "resume":
        await _resume_session_flow(ctx, arg)
    elif sub == "delete":
        try:
            deleted = await agent.delete_session(arg)
        except ValueError as exc:
            ui.add_system_message(str(exc), level="warning")
        else:
            ui.add_system_message(f"已删除会话: {arg}" if deleted else f"未找到会话: {arg}")
    else:
        ui.add_system_message(_SESSION_USAGE)


def _manual_entry(text: str) -> MemoryEntry:
    first, rest = _split(text)
    kind: MemoryType = "user"
    body = text
    if rest and first in ("user", "feedback", "project", "reference"):
        kind, body = first, rest
    line = " ".join(body.splitlines()[0].split()) or "Manual memory"
    slug = "-".join(re.findall("[a-zA-Z0-9]+", line)).lower()[:32].rstrip("-")
    if not slug:
        slug = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    return MemoryEntry(
        filename=f"manual-{slug}-{secrets.token_hex(2)}.md",
        name=line[:60],
        description=line[:120],
        type=kind,
        body=body,
    )


async def memory_command(ctx: CommandContext) -> None:
    agent, ui = ctx.agent, ctx.ui
    sub, arg = _split(ctx.raw_args)
    if sub in ("", "list", "view"):
        entries = await agent.list_memories()
        lines = [f"{e.filename} [{e.type}] {e.name} — {e.description}" for e in entries]
        ui.add_system_message("\n".join(lines) or "当前暂无已保存的长期记忆。")
    elif sub in ("show", "read"):
        if not arg:
            ui.add_system_message("用法：/memory show <filename>")
        elif entry := await agent.read_memory(arg):
            ui.add_system_message(
                f"{entry.filename} [{entry.type}] {entry.name}\n{entry.description}\n\n{entry.body}"
            )
        else:
            ui.add_system_message(f"未找到记忆: {arg}", level="warning")
    elif sub == "add":
        if not arg:
            ui.add_system_message("用法：/memory add [user|feedback|project|reference] <内容>")
            return
        for _ in range(5):
            entry = _manual_entry(arg)
            try:
                await agent.upsert_memory(entry, create_only=True)
            except FileExistsError:
                continue
            break
        else:
            raise RuntimeError("记忆文件名冲突，请重试。")
        hint = "下轮对话即生效" if agent.auto_memory_enabled else "自动记忆已关闭，仅保存到文件"
        ui.add_system_message(f"已保存记忆 [{entry.type}] {entry.filename}（{hint}）。")
    elif sub in ("delete", "rm"):
        if not arg:
            ui.add_system_message("用法：/memory delete <filename>")
        elif await agent.delete_memory(arg):
            ui.add_system_message(f"已删除记忆: {arg}。")
        else:
            ui.add_system_message(f"未找到记忆: {arg}", level="warning")
    elif sub == "clear":
        ui.add_system_message(
            "为防止误删长期记忆，/memory clear 暂不执行批量清空。"
            "请使用 /memory list 查看后通过 /memory delete <filename> 逐条删除。",
            level="warning",
        )
    else:
        ui.add_system_message(_MEMORY_USAGE)


COMMANDS = (
    Command("session", "查看和管理会话", "local-ui", session_command, usage=_SESSION_USAGE),
    Command(
        "resume",
        "恢复指定会话",
        "local-ui",
        resume_command,
        usage="/resume <session_id>",
        arg_prompt="用法：/resume <session_id>",
    ),
    Command("memory", "查看和管理长期记忆", "local", memory_command, usage=_MEMORY_USAGE),
)
