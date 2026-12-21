import asyncio

import pytest


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("default", ("allow", "ask", "ask", "ask", "allow")),
        ("acceptEdits", ("allow", "allow", "allow", "ask", "allow")),
        ("plan", ("allow", "allow", "deny", "deny", "deny")),
        ("bypassPermissions", ("allow", "allow", "allow", "allow", "allow")),
    ],
)
def test_permission_matrix(policy, mode, expected):
    from treejcode.security.engine import PermissionEngine
    from treejcode.security.rules import RuleStore

    registry, ctx, config = policy
    engine = PermissionEngine(RuleStore(ctx.cwd, config))
    cases = [
        ("ReadFile", {"path": "notes"}, False),
        ("WriteFile", {"path": "plan.md"}, False),
        ("EditFile", {"path": "notes"}, False),
        ("Bash", {"command": "git status"}, False),
        ("Bash", {"command": "git status"}, True),
    ]
    decisions = [
        engine.evaluate(registry.get(name), params, ctx, mode, sandbox_auto_allow_active=sandbox)
        for name, params, sandbox in cases
    ]
    assert tuple(decision.action for decision in decisions) == expected
    if mode in ("default", "acceptEdits"):
        assert decisions[-1].layer == "os_sandbox_auto_allow"


@pytest.mark.parametrize("mode", ["default", "acceptEdits", "bypassPermissions"])
def test_blacklist_and_deny_rule_apply_even_in_sandbox_and_bypass_mode(policy, mode):
    from treejcode.security.engine import PermissionEngine
    from treejcode.security.rules import RuleStore

    registry, ctx, config = policy
    config.global_config_dir.mkdir()
    (config.global_config_dir / "permissions.json").write_text(
        '{"rules":[{"rule":"Bash(git *)","effect":"deny"},{"rule":"Bash","effect":"ask"}]}'
    )
    store = RuleStore(ctx.cwd, config)
    store.add_local_allow("Bash(*)")
    engine = PermissionEngine(store)
    for command, layer in [("git status", "rule"), ("rm -rf /", "blacklist")]:
        decision = engine.evaluate(
            registry.get("Bash"), {"command": command}, ctx, mode, sandbox_auto_allow_active=True
        )
        assert (decision.action, decision.layer) == ("deny", layer)
    decision = engine.evaluate(
        registry.get("Bash"), {"command": "pwd"}, ctx, mode, sandbox_auto_allow_active=True
    )
    assert decision.action == ("allow" if mode == "bypassPermissions" else "ask")


@pytest.mark.asyncio
async def test_plan_uses_canonical_target_and_rejects_other_writes(policy):
    from treejcode.security.engine import PermissionEngine
    from treejcode.security.middleware import PermissionMiddleware
    from treejcode.security.rules import RuleStore

    registry, ctx, config = policy
    store = RuleStore(ctx.cwd, config)
    store.add_local_allow("WriteFile(*)")
    store.add_local_allow("Bash")
    registry.add_middleware(PermissionMiddleware(PermissionEngine(store), get_mode=lambda: "plan"))
    result = await registry.execute(
        "WriteFile", {"path": "unrelated/../plan.md", "content": "ok"}, ctx
    )
    assert not result.is_error
    assert (ctx.cwd / "plan.md").read_text() == "ok"
    assert not (ctx.cwd / "unrelated").exists()
    assert (await registry.execute("WriteFile", {"path": "else", "content": "no"}, ctx)).is_error
    assert (await registry.execute("Bash", {"command": "pwd"}, ctx)).is_error


class Decisions:
    def __init__(self, *choices):
        self.choices = iter(choices)
        self.requests = []
        self.first_prompt = asyncio.Event()
        self.release = asyncio.Event()

    async def request_approval(self, request):
        self.requests.append(request)
        self.first_prompt.set()
        await self.release.wait()
        return next(self.choices)


@pytest.mark.parametrize("first_choice", ["allow_always", "allow_once"])
@pytest.mark.asyncio
async def test_pending_asks_are_serial_and_rechecked_after_allow_always(policy, first_choice):
    from treejcode.security.engine import PermissionEngine
    from treejcode.security.middleware import PermissionMiddleware
    from treejcode.security.rules import RuleStore

    registry, ctx, config = policy
    (ctx.cwd / "sample").write_text("content")
    config.global_config_dir.mkdir()
    (config.global_config_dir / "permissions.json").write_text(
        '{"rules":[{"rule":"ReadFile(sample)","effect":"ask"}]}'
        if first_choice == "allow_once"
        else '{"rules":[]}'
    )
    handler = Decisions(first_choice, "allow_once")
    store = RuleStore(ctx.cwd, config)
    registry.add_middleware(PermissionMiddleware(PermissionEngine(store), approval_handler=handler))
    name, params = (
        ("ReadFile", {"path": "sample"})
        if first_choice == "allow_once"
        else ("Bash", {"command": "pwd"})
    )
    first = asyncio.create_task(registry.execute(name, params, ctx))
    await asyncio.wait_for(handler.first_prompt.wait(), 2)
    second = asyncio.create_task(registry.execute(name, params, ctx))
    await asyncio.sleep(0)
    assert len(handler.requests) == 1
    handler.release.set()
    assert all(not result.is_error for result in await asyncio.gather(first, second))
    assert len(handler.requests) == (1 if first_choice == "allow_always" else 2)


@pytest.mark.parametrize("interactive", [False, True])
@pytest.mark.asyncio
async def test_user_denial_and_missing_handler_return_tool_error(policy, interactive):
    from treejcode.security.engine import PermissionEngine
    from treejcode.security.middleware import PermissionMiddleware
    from treejcode.security.rules import RuleStore

    registry, ctx, config = policy
    handler = Decisions("deny") if interactive else None
    if handler is not None:
        handler.release.set()
    registry.add_middleware(
        PermissionMiddleware(PermissionEngine(RuleStore(ctx.cwd, config)), approval_handler=handler)
    )
    result = await registry.execute("WriteFile", {"path": "new.txt", "content": "no"}, ctx)
    assert result.is_error
    assert (
        "denied by user" if interactive else "no interactive approval handler"
    ) in result.content
    assert result.metadata == {
        "blocked_by_security": True,
        "security_layer": "mode",
        "security_reason": "WriteFile requires approval in default mode.",
    }
    assert not (ctx.cwd / "new.txt").exists()


@pytest.mark.parametrize(
    ("name", "params", "mode", "layer"),
    [
        (
            "WriteFile",
            {"path": ".treejcode/config.yaml", "content": "no"},
            "bypassPermissions",
            "sensitive_path",
        ),
        ("Bash", {"command": "cat /etc/shadow"}, "bypassPermissions", "blacklist"),
        ("ReadFile", {"path": "../other"}, "dontAsk", "path_sandbox"),
        ("ReadFile", {"path": "restricted"}, "default", "rule"),
        ("Bash", {"command": "pwd"}, "plan", "mode"),
    ],
)
async def test_denied_call_reports_policy_layer(policy, name, params, mode, layer):
    from treejcode.security.engine import PermissionEngine
    from treejcode.security.middleware import PermissionMiddleware
    from treejcode.security.rules import RuleStore

    registry, ctx, config = policy
    config.global_config_dir.mkdir()
    (config.global_config_dir / "permissions.json").write_text(
        '{"rules":[{"rule":"ReadFile(restricted)","effect":"deny"}]}'
    )
    middleware = PermissionMiddleware(
        PermissionEngine(RuleStore(ctx.cwd, config)), get_mode=lambda: mode
    )

    async def forbidden(*args):
        pytest.fail("denied call reached execution")

    result = await middleware(registry.get(name), params, ctx, forbidden)
    assert result.is_error and result.content.startswith("Permission denied: ")
    assert result.metadata == {
        "blocked_by_security": True,
        "security_layer": layer,
        "security_reason": result.content.removeprefix("Permission denied: "),
    }


async def test_rule_save_failure_is_not_a_security_block(policy, monkeypatch):
    from treejcode.security.engine import PermissionEngine
    from treejcode.security.middleware import PermissionMiddleware
    from treejcode.security.rules import RuleStore

    def fail_save(rule):
        raise OSError("storage error")

    registry, ctx, config = policy
    store = RuleStore(ctx.cwd, config)
    monkeypatch.setattr(store, "add_local_allow", fail_save)
    handler = Decisions("allow_always")
    handler.release.set()
    registry.add_middleware(PermissionMiddleware(PermissionEngine(store), approval_handler=handler))
    result = await registry.execute("WriteFile", {"path": "new.txt", "content": "no"}, ctx)
    assert result.is_error and result.content == "Could not save permission rule: storage error"
    assert result.metadata == {}
    assert not (ctx.cwd / "new.txt").exists()


@pytest.mark.parametrize("name", ["Glob", "Grep"])
async def test_search_skips_entries_outside_approved_scope(policy, name):
    from treejcode.security.engine import PermissionEngine
    from treejcode.security.middleware import PermissionMiddleware
    from treejcode.security.rules import RuleStore

    registry, ctx, config = policy
    outside = ctx.cwd.parent / "outside"
    outside.mkdir()
    (outside / "private.txt").write_text("external-marker")
    (ctx.cwd / "visible.txt").write_text("workspace-marker")
    (ctx.cwd / "linked.txt").symlink_to(outside / "private.txt")
    (ctx.cwd / "linked-dir").symlink_to(outside, target_is_directory=True)
    registry.add_middleware(PermissionMiddleware(PermissionEngine(RuleStore(ctx.cwd, config))))
    pattern = "**/*.txt" if name == "Glob" else "marker"
    result = await registry.execute(name, {"pattern": pattern}, ctx)
    assert not result.is_error and "visible.txt" in result.content
    assert "linked.txt" not in result.content and "external-marker" not in result.content
    if name == "Glob":
        linked = await registry.execute(name, {"pattern": "linked-dir/*.txt"}, ctx)
        assert "private.txt" not in linked.content
        parent = await registry.execute(name, {"pattern": "../outside/*.txt"}, ctx)
        assert parent.is_error and "private.txt" not in parent.content


async def test_approval_does_not_transfer_to_changed_file_target(policy):
    from treejcode.security.engine import PermissionEngine
    from treejcode.security.middleware import PermissionMiddleware
    from treejcode.security.rules import RuleStore

    registry, ctx, config = policy
    path = ctx.cwd / "note"
    path.write_text("before approval")
    other = ctx.cwd / "different"
    other.write_text("different file")

    class ChangeTarget:
        async def request_approval(self, request):
            path.unlink()
            path.symlink_to(other)
            return "allow_always"

    store = RuleStore(ctx.cwd, config)
    registry.add_middleware(
        PermissionMiddleware(PermissionEngine(store), approval_handler=ChangeTarget())
    )
    result = await registry.execute("WriteFile", {"path": "note", "content": "after approval"}, ctx)
    assert result.is_error and "changed" in result.content
    assert result.metadata == {
        "blocked_by_security": True,
        "security_layer": "toctou",
        "security_reason": "file target changed during approval",
    }
    assert other.read_text() == "different file"
    assert not store.rules


async def test_mcp_approval_summarizes_arguments_and_persists_exact_rule(policy):
    from treejcode.security.engine import PermissionEngine
    from treejcode.security.middleware import PermissionMiddleware
    from treejcode.security.rules import RuleStore
    from treejcode.tools import BaseTool, ToolResult

    registry, ctx, config = policy
    handler = Decisions("allow_always")
    handler.release.set()
    name = "mcp__notes__lookup"

    async def execute(params, ctx):
        return ToolResult(content=params["query"])

    registry.register(BaseTool(name, "", {}, "command", execute))
    store = RuleStore(ctx.cwd, config)
    engine = PermissionEngine(store)
    tool = registry.get(name)
    assert engine.evaluate(tool, {}, ctx, "plan", sandbox_auto_allow_active=False).action == "deny"

    registry.add_middleware(PermissionMiddleware(engine, approval_handler=handler))
    query = "line\nbreak" + "x" * 200
    assert (await registry.execute(name, {"query": query}, ctx)).content == query
    (request,) = handler.requests
    assert request.suggested_rule == name
    assert request.summary.startswith(f'{name}({{"query": "line\\nbreak')
    assert "\n" not in request.summary and len(request.summary) <= 120
    persisted = RuleStore(ctx.cwd, config)
    assert persisted.match(name, {}).effect == "allow"
    assert persisted.match("mcp__notes__another", {}) is None
    assert engine.evaluate(tool, {}, ctx, "plan", sandbox_auto_allow_active=False).action == "allow"
    assert not (await registry.execute(name, {"query": "again"}, ctx)).is_error
    assert len(handler.requests) == 1
