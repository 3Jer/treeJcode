from treejcode.commands.models import Command, CommandContext

_REVIEW = """请审查当前 git diff（包括暂存区与工作区变更）中的代码改动，重点关注：
1. 逻辑正确性与边界条件
2. 安全隐患与权限边界
3. 性能风险与资源释放
4. 代码风格、可读性与测试覆盖"""


async def review_command(ctx: CommandContext) -> None:
    prompt = _REVIEW
    if ctx.raw_args:
        prompt += f"\n补充关注点：{ctx.raw_args}"
    ctx.ui.send_user_message(prompt, display_text=f"/review {ctx.raw_args}".strip())


COMMANDS = (
    Command("review", "审查当前 git diff", "prompt", review_command, usage="/review [focus]"),
)
