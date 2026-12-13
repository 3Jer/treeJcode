from collections.abc import Sequence

from treejcode.commands.models import Command, CommandContext
from treejcode.skills import SkillError, SkillLoadWarning

_USAGE = "/skills [list|show <name>|reload]"


def _warnings(warnings: Sequence[SkillLoadWarning]) -> list[str]:
    return [f"⚠ [{w.source}] {w.path} — {w.reason}" for w in warnings]


async def skills_command(ctx: CommandContext) -> None:
    agent = ctx.agent
    match ctx.raw_args.split():
        case [] | ["list"]:
            lines = []
            for meta in agent.list_skills():
                shadowed = ", ".join(meta.overridden_from)
                suffix = f"（覆盖 {shadowed}）" if shadowed else ""
                lines.append(
                    f"{meta.name} [{meta.mode}] [{meta.source}] {meta.description}{suffix}"
                )
            if not lines:
                lines.append("暂无可用 Skill。")
            lines.extend(_warnings(agent.skill_warnings()))
        case ["show", name]:
            try:
                doc = await agent.load_skill_document(name)
            except (SkillError, OSError) as exc:
                ctx.ui.add_system_message(str(exc), level="warning")
                return
            meta = doc.metadata
            allowed = meta.allowed_tools
            lines = [
                f"name: {meta.name}",
                f"description: {meta.description}",
                f"mode: {meta.mode}",
                f"source: {meta.source}",
                f"allowedTools: {list(allowed) if allowed is not None else '不限'}",
                f"model: {meta.model or '默认'}",
                f"entry_path: {meta.entry_path}",
            ]
            if meta.is_directory:
                lines.extend([f"base_dir: {meta.base_dir}", *(f"- {r}" for r in doc.resources)])
            lines.extend(["", doc.body])
        case ["reload"]:
            skills, warnings = await agent.reload_skills(ctx.registry)
            lines = [f"已重新加载 {len(skills)} 个 Skill。", *_warnings(warnings)]
        case _:
            lines = [f"用法：{_USAGE}"]
    ctx.ui.add_system_message("\n".join(lines))


COMMANDS = (Command("skills", "列出、查看或重新加载 Skill", "local", skills_command, usage=_USAGE),)
