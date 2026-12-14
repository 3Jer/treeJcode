import asyncio
import json

import httpx
import pytest

from treejcode.config import HookConfig
from treejcode.hooks.models import (
    AgentAction,
    CommandAction,
    HookContext,
    HookDefinition,
    HttpAction,
    PromptAction,
)


def definition(ctx, action):
    return HookDefinition("h", ctx.event, action, "project", ctx.cwd / "hooks.yaml")


async def test_command(tmp_path):
    from treejcode.hooks.executors import CommandActionExecutor

    ctx = HookContext("turn_start", tmp_path, message="a; $(touch unwanted) '")
    executor = CommandActionExecutor(HookConfig(max_output_bytes=1024))
    result = await executor.execute(
        definition(
            ctx,
            CommandAction(
                'pwd; printf "%s\\n" $MESSAGE "$TREEJCODE_HOOK_MESSAGE"; echo err >&2; exit 3'
            ),
        ),
        ctx,
    )
    assert result.status == "failed" and "code 3" in result.error
    assert result.output.splitlines() == [str(tmp_path), ctx.message, ctx.message, "err"]
    assert not (tmp_path / "unwanted").exists()
    big = await executor.execute(definition(ctx, CommandAction("printf '%010000d' 0")), ctx)
    assert big.status == "succeeded" and len(big.output.encode()) == 1024
    timeout = await asyncio.wait_for(
        executor.execute(definition(ctx, CommandAction("sleep 20 & wait", timeout=0.05)), ctx), 2
    )
    assert timeout.status == "failed" and "timed out" in timeout.error


async def test_command_cancel(tmp_path):
    from treejcode.hooks.executors import CommandActionExecutor

    ctx = HookContext("turn_start", tmp_path)
    command = CommandAction("touch ready; sleep 30 & wait")
    task = asyncio.create_task(CommandActionExecutor().execute(definition(ctx, command), ctx))
    async with asyncio.timeout(3):
        while not (tmp_path / "ready").exists():
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def test_prompt(tmp_path):
    from treejcode.core.prompt import PromptContext
    from treejcode.hooks.executors import PromptActionExecutor
    from treejcode.hooks.provider import HookReminderProvider

    provider = HookReminderProvider()
    executor = PromptActionExecutor(provider)
    context = PromptContext(tmp_path, "default", "plan.md", 1)
    for event in ("session_start", "turn_start", "pre_tool_use"):
        ctx = HookContext(event, tmp_path)
        action = PromptAction("hello $EVENT", reject=event == "pre_tool_use")
        result = await executor.execute(definition(ctx, action), ctx)
        assert result.output == f"hello {event}"
    before = provider.get_reminders(context)
    assert before == provider.get_reminders(context)
    assert [(x.source, x.placement, x.content) for x in before] == [
        ("hook:h", "prefix", "hello session_start"),
        ("hook:h", "suffix", "hello turn_start"),
    ]
    provider.drain_pending_suffix()
    assert provider.get_reminders(context) == before[:1]
    provider.reset_session()
    assert not provider.get_reminders(context)


@pytest.mark.parametrize("body", ['{"data":["$MESSAGE"]}', {"data": ["$MESSAGE"]}, ["$MESSAGE"]])
async def test_http(tmp_path, body):
    from treejcode.hooks.executors import HttpActionExecutor

    message = 'a"\\\r\nb'
    ctx = HookContext("startup", tmp_path, message=message)
    requests = []

    async def handle(request):
        requests.append(request)
        return httpx.Response(201, text="ok")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        action = HttpAction(
            "https://example.invalid/$EVENT", "PUT", (("X", "$MESSAGE"),), body, 0.5
        )
        result = await HttpActionExecutor(client).execute(definition(ctx, action), ctx)
        assert result.status == "succeeded" and result.output == "ok"
        (req,) = requests
        assert req.method == "PUT" and req.url.path == "/startup" and req.headers["X"] == 'a"\\b'
        assert req.extensions["timeout"]["read"] == 0.5
        assert json.loads(req.content) == (
            [message] if isinstance(body, list) else {"data": [message]}
        )
        if not isinstance(body, str):
            assert req.headers["content-type"] == "application/json"


async def test_http_failure(tmp_path):
    from treejcode.hooks.executors import HttpActionExecutor

    async def handle(req):
        if req.url.path == "/slow":
            await asyncio.Event().wait()
        if req.url.path == "/error":
            raise httpx.ReadError("oops")
        return httpx.Response(404)

    ctx = HookContext("startup", tmp_path, message="file:///x")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        for url in ("$MESSAGE", "https://x/slow", "https://x/error", "https://x/404"):
            hook = definition(ctx, HttpAction(url, timeout=0.01))
            result = await asyncio.wait_for(HttpActionExecutor(client).execute(hook, ctx), 2)
            assert result.status == "failed" and result.error


async def test_agent(tmp_path):
    from treejcode.hooks.executors import AgentActionExecutor

    class Runner:
        async def run(self, prompt, context, *, timeout_seconds):
            if prompt == "slow":
                await asyncio.Event().wait()
            if prompt == "fail":
                raise ValueError("runner failure")
            return f"{context.event} {prompt} {timeout_seconds}"

    ctx = HookContext("turn_end", tmp_path, message="msg")
    hook = definition(ctx, AgentAction("$MESSAGE", timeout=1.5))
    assert (await AgentActionExecutor(None).execute(hook, ctx)).status == "skipped"
    executor = AgentActionExecutor(Runner())
    assert (await executor.execute(hook, ctx)).output == "turn_end msg 1.5"
    for prompt in ("slow", "fail"):
        hook = definition(ctx, AgentAction(prompt, timeout=0.01))
        assert (await asyncio.wait_for(executor.execute(hook, ctx), 2)).status == "failed"


@pytest.mark.parametrize("template", ['"prefix: $MESSAGE"', "'prefix: $MESSAGE'"])
async def test_already_quoted_shell_template(tmp_path, template):
    from treejcode.hooks.executors import CommandActionExecutor

    ctx = HookContext("turn_start", tmp_path, message="a b $(printf nested) $ERROR")
    action = CommandAction("printf '%s' " + template)
    result = await CommandActionExecutor().execute(definition(ctx, action), ctx)
    assert result.output == "prefix: " + ctx.message


async def test_command_limits_both_streams_at_utf8_boundary(tmp_path):
    from treejcode.hooks.executors import CommandActionExecutor

    ctx = HookContext("startup", tmp_path)
    action = CommandAction("printf '%s' " + "中" * 1000 + " >&2; exit 1")
    result = await CommandActionExecutor(HookConfig(max_output_bytes=1024)).execute(
        definition(ctx, action), ctx
    )
    assert result.output == "中" * 341
    assert result.error == "Command exited with code 1: " + "中" * 341
