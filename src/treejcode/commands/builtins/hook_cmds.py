"""Local hook inspection and reload commands."""

from dataclasses import asdict

from treejcode.commands.models import Command, CommandContext
from treejcode.hooks import CommandAction, HookDefinition, HookLoadWarning

_USAGE = "/hooks [list|show <id>|reload]"


def _warnings(warnings: tuple[HookLoadWarning, ...]) -> list[str]:
    return [f"⚠ [{w.source}] {w.path} {w.hook_id or ''} — {w.reason}" for w in warnings]


def _summary(hook: HookDefinition) -> str:
    action = hook.action
    badges = [
        ("disabled", not hook.enabled),
        ("once", hook.once),
        ("async", hook.is_async),
        ("reject", action.reject),
        ("reject_on_nonzero", isinstance(action, CommandAction) and action.reject_on_nonzero),
    ]
    fields = [hook.id, hook.event, action.type, f"[{hook.source}]"]
    fields.extend(f"[{label}]" for label, active in badges if active)
    fields.append(f"if: {hook.raw_condition or 'true'}")
    if hook.overridden_from:
        fields.append(f"overridden_from: {' → '.join(hook.overridden_from)}")
    return " ".join(fields)


def _details(hook: HookDefinition) -> list[str]:
    return [
        f"id: {hook.id}",
        f"explicit_id: {hook.explicit_id}",
        f"name: {hook.name or '—'}",
        f"source: {hook.source}",
        f"source_path: {hook.source_path}",
        f"enabled: {hook.enabled}",
        f"event: {hook.event}",
        f"if: {hook.raw_condition or 'true'}",
        f"once: {hook.once}",
        f"async: {hook.is_async}",
        *(f"action.{key}: {value}" for key, value in asdict(hook.action).items()),
        f"overridden_from: {' → '.join(hook.overridden_from) or '—'}",
    ]


async def hooks_command(ctx: CommandContext) -> None:
    agent = ctx.agent
    match ctx.raw_args.split():
        case [] | ["list"]:
            enabled = agent.hook_engine and agent.hook_engine.enabled
            lines = ["Hooks: enabled" if enabled else "Hooks: disabled"]
            hooks = agent.list_hooks()
            lines.extend(_summary(hook) for hook in hooks)
            if not hooks:
                lines.append("暂无已配置的 Hook。")
            lines.extend(_warnings(agent.hook_warnings()))
        case ["show", hook_id]:
            matches = [h for h in agent.list_hooks() if h.id == hook_id]
            if not matches:
                ctx.ui.add_system_message(f"未找到 Hook {hook_id}。", level="warning")
                return
            lines = ["\n".join(_details(hook)) for hook in matches]
        case ["reload"]:
            result = await agent.reload_hooks()
            lines = [f"已重新加载 {len(result.hooks)} 个 Hook。", *_warnings(result.warnings)]
        case _:
            lines = [f"用法：{_USAGE}"]
    ctx.ui.add_system_message("\n".join(lines))


COMMANDS = (Command("hooks", "列出、查看或重新加载 Hook", "local", hooks_command, usage=_USAGE),)
