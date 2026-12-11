from pathlib import Path

import pytest


def test_allowed_roots_use_path_containment(policy):
    from treejcode.security.path_sandbox import allowed_roots, resolve_sandbox_path

    _, ctx, config = policy
    config = config.model_copy(update={"extra_allowed_roots": ("../extra",)})
    roots = allowed_roots(ctx.cwd, config)
    for path in ("a.txt", "../scratch/a.txt", "../extra/a.txt"):
        assert any(resolve_sandbox_path(path, ctx.cwd).is_relative_to(root) for root in roots)
    assert not any(
        resolve_sandbox_path("../project-evil/a.txt", ctx.cwd).is_relative_to(root)
        for root in roots
    )


def test_resolves_existing_symlinks_and_nonexistent_tails(policy):
    from treejcode.security.path_sandbox import resolve_sandbox_path

    _, ctx, _ = policy
    outside = ctx.cwd.parent / "outside"
    outside.mkdir()
    file = outside / "x.txt"
    file.touch()
    (ctx.cwd / "link-file").symlink_to(file)
    (ctx.cwd / "link-dir").symlink_to(outside, target_is_directory=True)
    assert resolve_sandbox_path("link-file", ctx.cwd) == file
    assert resolve_sandbox_path("link-dir/new/nested.txt", ctx.cwd) == outside / "new/nested.txt"
    assert resolve_sandbox_path("link-dir/../x.txt", ctx.cwd) == outside.parent / "x.txt"


def test_rejects_nul_and_symlink_loop(policy):
    from treejcode.security.path_sandbox import PathResolutionError, resolve_sandbox_path

    _, ctx, _ = policy
    (ctx.cwd / "loop").symlink_to("loop")
    with pytest.raises(PathResolutionError):
        resolve_sandbox_path("loop/child", ctx.cwd)
    with pytest.raises(ValueError):
        resolve_sandbox_path("bad\x00path", ctx.cwd)


@pytest.mark.parametrize("name", ["ReadFile", "WriteFile", "EditFile", "Glob", "Grep"])
def test_all_file_tools_require_approval_for_outside_path(policy, name):
    from treejcode.security.engine import PermissionEngine
    from treejcode.security.rules import RuleStore

    registry, ctx, config = policy
    tool = registry.get(name)
    store = RuleStore(ctx.cwd, config)
    store.add_local_allow(f"{name}(*)")
    engine = PermissionEngine(store)
    decision = engine.evaluate(
        tool,
        {"path": "../outside", "pattern": "*"},
        ctx,
        "acceptEdits",
        sandbox_auto_allow_active=False,
    )
    assert (decision.action, decision.layer) == ("ask", "path_sandbox")
    assert decision.out_of_sandbox
    assert decision.suggested_rule is None
    assert (
        engine.evaluate(
            tool, {"path": "../outside"}, ctx, "bypassPermissions", sandbox_auto_allow_active=False
        ).action
        == "allow"
    )


@pytest.mark.parametrize("tool_name", ["WriteFile", "EditFile"])
@pytest.mark.parametrize(
    "target",
    [
        "config.json",
        "config.yaml",
        "config.yml",
        "permissions.json",
        "permissions.local.json",
        "permissions.yaml",
        "permissions.local.yaml",
        "skills",
        "skills/nested/foo.md",
    ],
)
@pytest.mark.parametrize("scope", ["project", "global"])
def test_sensitive_paths_are_hard_denied(policy, tool_name, target, scope):
    from treejcode.security.engine import PermissionEngine
    from treejcode.security.rules import RuleStore

    registry, ctx, config = policy
    store = RuleStore(ctx.cwd, config)
    store.add_local_allow(f"{tool_name}(*)")
    root = config.global_config_dir if scope == "global" else ctx.cwd / ".treejcode"
    decision = PermissionEngine(store).evaluate(
        registry.get(tool_name),
        {"path": str(root / target)},
        ctx,
        "bypassPermissions",
        sandbox_auto_allow_active=True,
    )
    assert (decision.action, decision.layer) == ("deny", "sensitive_path")


def test_sensitive_write_denied_through_alias_in_both_directions(policy):
    from treejcode.security.engine import PermissionEngine
    from treejcode.security.rules import RuleStore

    registry, ctx, config = policy
    config_dir = ctx.cwd / ".treejcode"
    config_dir.mkdir()
    redirected = ctx.cwd / "redirected"
    redirected.touch()
    (config_dir / "config.json").symlink_to(redirected)
    (ctx.cwd / "alias").symlink_to(config_dir, target_is_directory=True)
    engine = PermissionEngine(RuleStore(ctx.cwd, config))
    for path in ("alias/config.yaml", "redirected", ".treejcode/config.json"):
        decision = engine.evaluate(
            registry.get("WriteFile"),
            {"path": path},
            ctx,
            "bypassPermissions",
            sandbox_auto_allow_active=False,
        )
        assert (decision.action, decision.layer) == ("deny", "sensitive_path")


def test_tilde_uses_home(policy, monkeypatch):
    from treejcode.security.path_sandbox import resolve_sandbox_path

    _, ctx, _ = policy
    monkeypatch.setenv("HOME", str(ctx.cwd))
    assert resolve_sandbox_path("~/project.txt", Path("/")) == ctx.cwd / "project.txt"
