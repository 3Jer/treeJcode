import json

import pytest


def write_rules(path, *rules):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"rules": [{"rule": text, "effect": effect} for text, effect in rules]})
    )


@pytest.mark.parametrize(
    ("raw", "name", "pattern"), [("Bash(git *)", "Bash", "git *"), ("ReadFile", "ReadFile", "*")]
)
def test_parse_rule(raw, name, pattern):
    from treejcode.security.rules import parse_rule

    rule = parse_rule(raw, "deny")
    assert (rule.tool_name, rule.pattern, rule.effect) == (name, pattern, "deny")


@pytest.mark.parametrize("raw", ["", "(git *)", "Bash(git *", "Bash)x", "Bash(foo))", "Bash()"])
def test_malformed_rule(raw):
    from treejcode.security.rules import parse_rule

    with pytest.raises(ValueError):
        parse_rule(raw, "deny")


def test_rule_precedence_across_files_and_path_aliases(policy):
    from treejcode.security.rules import RuleStore

    _, ctx, config = policy
    project = ctx.cwd / ".treejcode"
    write_rules(config.global_config_dir / "permissions.json", ("ReadFile(src/*)", "deny"))
    write_rules(project / "permissions.json", ("ReadFile", "allow"), ("ReadFile(.env*)", "ask"))
    write_rules(
        project / "permissions.local.json",
        ("ReadFile(src/*)", "allow"),
        ("ReadFile(.env*)", "allow"),
    )
    rules = RuleStore(ctx.cwd, config)
    assert len(rules.rules) == 5
    for path in ("./src/a.py", str(ctx.cwd / "src/a.py")):
        assert rules.match("ReadFile", {"path": path}).effect == "deny"
    assert rules.match("ReadFile", {"path": "sub/.env.local"}).effect == "ask"
    assert rules.match("ReadFile", {"path": "ok.txt"}).effect == "allow"


def test_malformed_configuration_reports_file(policy):
    from treejcode.security.rules import PermissionConfigError, RuleStore

    _, ctx, config = policy
    config.global_config_dir.mkdir()
    path = config.global_config_dir / "permissions.json"
    path.write_text("{")
    with pytest.raises(PermissionConfigError, match="permissions.json"):
        RuleStore(ctx.cwd, config)


def test_compound_shell_allow_rules_and_substitutions(policy):
    from treejcode.security.rules import RuleStore

    _, ctx, config = policy
    rules = RuleStore(ctx.cwd, config)
    rules.add_local_allow("Bash(git *)")
    for command in ("git status", "git status --short", "git status && git log"):
        assert rules.match("Bash", {"command": command}).effect == "allow"
    for command in ("git status && rm -rf build", "git log $(cat /dev/null)"):
        assert rules.match("Bash", {"command": command}) is None


def test_bash_deny_and_ask_match_subcommands_inside_substitutions(policy):
    from treejcode.security.rules import RuleStore

    _, ctx, config = policy
    write_rules(
        config.global_config_dir / "permissions.json",
        ("Bash(git *)", "allow"),
        ("Bash(cat *)", "deny"),
        ("Bash(echo *)", "ask"),
    )
    rules = RuleStore(ctx.cwd, config)
    assert rules.match("Bash", {"command": "git status ; echo x"}).effect == "ask"
    assert rules.match("Bash", {"command": 'git log "$(cat /dev/null)"'}).effect == "deny"


def test_local_rule_is_atomic_deduplicated_and_hot_reloaded(policy, monkeypatch):
    from treejcode.security.rules import RuleStore

    _, ctx, config = policy
    rules = RuleStore(ctx.cwd, config)
    target = ctx.cwd / ".treejcode/permissions.local.json"
    rules.add_local_allow("Bash(git status *)")
    rules.add_local_allow("Bash(git status *)")
    entries = json.loads(target.read_text())["rules"]
    assert [(entry["rule"], entry["effect"]) for entry in entries] == [
        ("Bash(git status *)", "allow")
    ]
    for command in ("git status", "git status --short"):
        assert rules.match("Bash", {"command": command}).effect == "allow"
    assert rules.match("Bash", {"command": "git status2"}) is None

    def replace_fails(*args):
        raise OSError("staging failure")

    monkeypatch.setattr("os.replace", replace_fails)
    with pytest.raises(OSError, match="staging failure"):
        rules.add_local_allow("Bash(pwd *)")
    assert json.loads(target.read_text())["rules"] == entries
    assert rules.match("Bash", {"command": "pwd"}) is None
    assert list(target.parent.iterdir()) == [target]


def test_multiple_stores_do_not_lose_simultaneous_local_approvals(policy, monkeypatch):
    import os
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from treejcode.security.rules import RuleStore

    _, ctx, config = policy
    first = RuleStore(ctx.cwd, config)
    second = RuleStore(ctx.cwd, config)
    first_staged = Event()
    second_published = Event()
    release = Event()
    replace = os.replace

    def hold_first_replace(source, target):
        if "Bash(pwd *)" in source.read_text():
            first_staged.set()
            assert release.wait(2)
            replace(source, target)
        else:
            replace(source, target)
            second_published.set()

    monkeypatch.setattr(os, "replace", hold_first_replace)
    with ThreadPoolExecutor(2) as pool:
        original = pool.submit(first.add_local_allow, "Bash(pwd *)")
        assert first_staged.wait(2)
        peer = pool.submit(second.add_local_allow, "Bash(ls *)")
        try:
            second_published.wait(0.1)
        finally:
            release.set()
        original.result(2)
        peer.result(2)
    persisted = RuleStore(ctx.cwd, config)
    assert {rule.rule for rule in persisted.rules} == {"Bash(pwd *)", "Bash(ls *)"}


def test_mcp_tool_globs_respect_rule_precedence(policy):
    from treejcode.security.rules import RuleStore, parse_rule

    _, ctx, config = policy
    write_rules(
        config.global_config_dir / "permissions.json",
        ("mcp__notes__*", "allow"),
        ("mcp__notes__edit_*", "ask"),
        ("mcp__notes__edit_locked", "deny"),
    )
    rules = RuleStore(ctx.cwd, config)
    assert rules.match("mcp__notes__read", {}).effect == "allow"
    assert rules.match("mcp__notes__edit_public", {}).effect == "ask"
    assert rules.match("mcp__notes__edit_locked", {}).effect == "deny"
    assert rules.match("mcp__other__edit_locked", {}) is None
    for rule in ("*", "**", "**(*)"):
        with pytest.raises(ValueError):
            parse_rule(rule, "allow")
