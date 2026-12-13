import asyncio

import pytest

from treejcode import commands
from treejcode.commands import Command, CommandRegistry, parse_command


async def test_dispatch_guards_and_canonical_context(agent, ui):
    registry = CommandRegistry()
    calls = []

    async def handle(ctx):
        calls.append(ctx)

    cmd = registry.register(
        Command("run", "执行", "local", handle, aliases=("r",), arg_prompt="请输入内容")
    )
    registry.register(Command("private", "内部", "local", handle, hidden=True))
    dispatcher = commands.CommandDispatcher(registry)
    for raw in ("/", "/missing", "/r"):
        await dispatcher.dispatch(parse_command(raw), agent=agent, ui=ui)
    assert "/run, /r" in ui.notices[0][0] and "private" not in ui.notices[0][0]
    assert ui.notices[1:] == [
        ("未知命令: /missing。输入 /help 查看可用命令", "warning"),
        ("请输入内容", "info"),
    ]
    assert not calls
    parsed = parse_command("/R go")
    signal = asyncio.Event()
    assert dispatcher.resolve(parsed) is cmd
    assert await dispatcher.dispatch(parsed, agent=agent, ui=ui, cancel_event=signal) is cmd
    assert calls == [commands.CommandContext("run", "go", agent, registry, ui, signal)]


async def test_dispatch_contains_errors_but_propagates_cancellation(agent, ui):
    async def handle(ctx):
        if ctx.raw_args:
            raise asyncio.CancelledError
        raise RuntimeError("broken")

    registry = CommandRegistry()
    registry.register(Command("run", "执行", "local", handle))
    dispatcher = commands.CommandDispatcher(registry)
    await dispatcher.dispatch(parse_command("/run"), agent=agent, ui=ui)
    with pytest.raises(asyncio.CancelledError):
        await dispatcher.dispatch(parse_command("/run cancel"), agent=agent, ui=ui)
    assert ui.notices == [("命令 /run 执行失败: broken", "error")]
    assert not agent.conversation.messages
