import asyncio

import httpx
import pytest
import yaml

from treejcode.config import HookConfig, SecurityConfig
from treejcode.hooks.models import HookContext


async def build(path, items, config=None, **kwargs):
    from treejcode.hooks import HookEngine

    root = path / ".treejcode"
    root.mkdir(parents=True, exist_ok=True)
    (root / "config.yaml").write_text(yaml.safe_dump({"hooks": items}))
    engine = HookEngine(path, SecurityConfig(global_config_dir=path / "global"), config, **kwargs)
    result = await engine.initialize()
    assert not result.warnings
    return engine


def guard(action, **flags):
    return dict(event="pre_tool_use", action=action, **flags)


@pytest.mark.parametrize(
    "cmd,dynamic,expected",
    [
        ("exit 0", True, False),
        ("echo no >&2; exit 2", True, True),
        ("sleep 20", True, True),
        ("sleep 20", False, True),
        ("exit 0", False, True),
        ("exit 1", False, True),
    ],
)
async def test_guard(tmp_path, cmd, dynamic, expected):
    calls = []
    engine = await build(
        tmp_path,
        [
            guard(dict(type="prompt", prompt="no"), reject=True, **{"if": "tool != Bash"}),
            guard(dict(type="command", command="exit 9")),
            guard(
                dict(type="command", command=cmd, timeout=0.1),
                reject=not dynamic,
                reject_on_nonzero=dynamic,
                id="gate",
            ),
            guard(dict(type="prompt", prompt="after")),
        ],
        on_execution=calls.append,
    )
    ctx = HookContext("pre_tool_use", tmp_path, tool_name="bash")
    rejection, results = await engine.run_pre_tool_hooks(ctx)
    assert bool(rejection) == expected and tuple(calls) == results
    assert results[0].status == "failed"
    if expected:
        assert len(calls) == 2 and calls[1].status == "rejected" and calls[1].rejected
        assert rejection.hook_id == "gate" and rejection.reason == calls[1].reject_reason
        assert rejection.reason
        if "echo" in cmd:
            assert rejection.reason == "no"
    else:
        assert len(calls) == 3 and results[-1].output == "after"
    await engine.aclose()


async def test_unconfigured_agent_reject(tmp_path):
    engine = await build(tmp_path, [guard(dict(type="agent", message="x"), reject=True, once=True)])
    ctx = HookContext("pre_tool_use", tmp_path)
    rejection, _ = await engine.run_pre_tool_hooks(ctx)
    assert "not configured" in rejection.reason
    assert await engine.run_pre_tool_hooks(ctx) == (None, ())


def once(background=False):
    return dict(
        event="startup", action=dict(type="agent", prompt="x"), once=True, **{"async": background}
    )


async def test_once(tmp_path):
    calls = []
    release = asyncio.Event()
    started = asyncio.Event()

    class Runner:
        async def run(self, prompt, ctx, *, timeout_seconds):
            calls.append(ctx.cwd)
            started.set()
            await release.wait()
            if len(calls) == 1:
                raise RuntimeError("retry")
            return "ok"

    async def fire(engine):
        return await engine.run_hooks("startup", HookContext("startup", tmp_path))

    engine = await build(tmp_path, [once()], agent_runner=Runner())
    task = asyncio.create_task(fire(engine))
    await asyncio.wait_for(started.wait(), 1)
    assert not await fire(engine)
    assert len(calls) == 1
    release.set()
    assert (await task)[0].status == "failed"
    assert (await fire(engine))[0].status == "succeeded"
    assert not await fire(engine)
    other = await build(tmp_path / "other", [once()], agent_runner=Runner())
    assert await fire(other)
    assert not await fire(engine)
    engine.reset_session_state()
    assert await fire(engine)
    await engine.reload()
    assert await fire(engine)


@pytest.mark.parametrize("cancel", [True, False])
async def test_background(tmp_path, cancel):
    started = asyncio.Event()
    release = asyncio.Event()
    finished = []
    calls = []

    class Runner:
        async def run(self, prompt, ctx, *, timeout_seconds):
            started.set()
            try:
                await release.wait()
                return "ok"
            finally:
                finished.append(ctx.session_id)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(200))
    ) as client:
        engine = await build(
            tmp_path,
            [once(True)],
            HookConfig(drain_timeout_seconds=0.03),
            agent_runner=Runner(),
            http_client=client,
            on_execution=calls.append,
        )
        ctx = HookContext("startup", tmp_path, "old")
        assert (await engine.run_hooks("startup", ctx))[0].status == "scheduled"
        assert not await engine.run_hooks("startup", ctx)
        await asyncio.wait_for(started.wait(), 1)
        engine.reset_session_state()
        if not cancel:
            release.set()
        await engine.aclose()
        assert finished == ["old"] and not engine._background_tasks and not client.is_closed
        assert [r.status for r in calls] == ([] if cancel else ["succeeded"])
        assert not engine._once_state


async def test_disabled(tmp_path):
    engine = await build(tmp_path, [once()], HookConfig(enabled=False))
    assert not await engine.run_hooks("startup", HookContext("startup", tmp_path))
    assert await engine.run_pre_tool_hooks(HookContext("pre_tool_use", tmp_path)) == (None, ())


async def test_owned_http_client_setup_and_shutdown(tmp_path, monkeypatch):
    import threading

    created = []
    client_type = httpx.AsyncClient

    def factory():
        transport = httpx.MockTransport(lambda req: httpx.Response(200, text="ok"))
        client = client_type(transport=transport)
        created.append((threading.get_ident(), client))
        return client

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    engine = await build(
        tmp_path, [dict(event="startup", action=dict(type="http", url="https://example.invalid"))]
    )
    ctx = HookContext("startup", tmp_path)
    results = await asyncio.gather(*(engine.run_hooks("startup", ctx) for _ in range(2)))
    assert all(r[0].output == "ok" for r in results)
    await engine.aclose()
    ((worker, client),) = created
    assert client.is_closed and worker != threading.get_ident()
