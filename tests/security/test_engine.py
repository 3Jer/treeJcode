from treejcode.security.engine import PermissionEngine
from treejcode.security.path_sandbox import config_roots, sensitive_targets
from treejcode.security.rules import RuleStore


def test_dont_ask(policy):
    registry, ctx, config = policy
    config.global_config_dir.mkdir()
    (config.global_config_dir / "permissions.json").write_text(
        '{"rules":[{"rule":"ReadFile(secret)","effect":"ask"}]}'
    )
    store = RuleStore(ctx.cwd, config)
    engine = PermissionEngine(store)

    def decide(name, params, sandbox=False, mode="dontAsk"):
        return engine.evaluate(
            registry.get(name), params, ctx, mode, sandbox_auto_allow_active=sandbox
        )

    assert decide("ReadFile", {"path": "ok"}).action == "allow"
    assert decide("Bash", {"command": "pwd"}, True).action == "allow"
    for name, params, layer in [
        ("Bash", {"command": "pwd"}, "mode"),
        ("WriteFile", {"path": "test"}, "mode"),
        ("ReadFile", {"path": "secret"}, "rule"),
        ("ReadFile", {"path": "../out"}, "path_sandbox"),
        ("EditFile", {"path": ".treejcode/skills/a"}, "sensitive_path"),
    ]:
        d = decide(name, params)
        assert (d.action, d.layer, d.suggested_rule) == ("deny", layer, None)
        assert "dontAsk" in d.reason
    store.add_local_allow("WriteFile(*)")
    assert decide("WriteFile", {"path": "test"}).action == "allow"
    for root in config_roots(ctx.cwd, config):
        directory = root / "agents"
        assert directory in sensitive_targets(ctx.cwd, config)
        for path in [directory, directory / "x.md"]:
            for mode, expected in [("bypassPermissions", "ask"), ("dontAsk", "deny")]:
                d = decide("WriteFile", {"path": str(path)}, mode=mode)
                assert (d.action, d.layer, d.out_of_sandbox) == (expected, "sensitive_path", True)
                assert d.suggested_rule is None and d.rewritten_params["path"] == str(path)
