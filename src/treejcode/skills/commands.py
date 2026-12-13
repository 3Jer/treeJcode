from treejcode.commands.models import Command, CommandContext, CommandHandler
from treejcode.commands.registry import CommandRegistry

from .manager import SkillManager
from .models import SkillLoadWarning


def _make_skill_handler(name: str) -> CommandHandler:
    async def invoke(ctx: CommandContext) -> None:
        ctx.ui.invoke_skill(name, ctx.raw_args, display_text=f"/{name} {ctx.raw_args}".strip())

    return invoke


def sync_skill_commands(
    registry: CommandRegistry, manager: SkillManager
) -> tuple[SkillLoadWarning, ...]:
    registry.unregister_by_source("skill")
    warnings = []
    for skill in manager.list_skills():
        if existing := registry.find(skill.name):
            warnings.append(
                SkillLoadWarning(
                    path=skill.entry_path,
                    source=skill.source,
                    skill_name=skill.name,
                    reason=(
                        f"Skill '{skill.name}' conflicts with built-in command '/{existing.name}'; "
                        "skipped Slash Command registration (still invocable via LoadSkill)."
                    ),
                )
            )
            continue
        registry.register(
            Command(
                name=skill.name,
                description=skill.description,
                type="prompt",
                source="skill",
                usage=f"/{skill.name} [args]",
                details=f"Skill ({skill.mode}, {skill.source})",
                handler=_make_skill_handler(skill.name),
            )
        )
    return tuple(warnings)
