import pytest
import yaml

from treejcode.config import HookConfig, SecurityConfig


@pytest.fixture
def files(tmp_path):
    project = tmp_path / ".treejcode"
    project.mkdir()
    root = tmp_path / "global"
    root.mkdir()
    return root / "config.yaml", project / "config.yaml", project / "config.local.yaml"


def load(tmp_path, allow=True):
    from treejcode.hooks.loader import load_hooks

    return load_hooks(
        tmp_path,
        SecurityConfig(global_config_dir=tmp_path / "global"),
        HookConfig(allow_project_hooks=allow),
    )


def item(**kw):
    return {"event": "startup", "action": {"type": "prompt", "message": "ok"}, **kw}


def test_merge(files, tmp_path):
    for file in files:
        file.write_text(
            yaml.safe_dump({"other": 1, "hooks": [item(id="a", enabled=file != files[2]), item()]})
        )
    result = load(tmp_path)
    assert not result.warnings
    first, *others = result.hooks
    assert not first.enabled and first.overridden_from == ("global", "project")
    assert first.source_path == files[2] and first.action.prompt == "ok"
    assert [h.id for h in others] == ["global:1", "project:1", "local:1"]
    assert [h.id for h in load(tmp_path, False).hooks] == ["a", "global:1"]


@pytest.mark.parametrize("bad", ["hooks: [", "hooks: 1", "- nope"])
def test_invalid_file_and_duplicate_id(files, tmp_path, bad):
    files[0].write_text(bad)
    files[1].write_text(yaml.safe_dump({"hooks": [item(id="one"), item(id="one", name="new")]}))
    result = load(tmp_path)
    assert [w.source for w in result.warnings] == ["global", "project"]
    assert result.hooks[0].name == "new" and len(result.hooks) == 1


def test_validation(files, tmp_path):
    invalid = [
        None,
        {},
        item(event="error"),
        item(event=[]),
        item(id=" "),
        item(name=False),
        item(once=1),
        item(enabled="false"),
        item(**{"async": True, "event": "pre_tool_use"}),
        item(event="post_tool_use", reject=True),
        item(event="pre_tool_use", reject_on_nonzero=True),
        item(action=dict(type="command", command="ok", reject_on_nonzero=True)),
        item(
            event="pre_tool_use",
            reject=True,
            action=dict(type="command", command="ok", reject=False),
        ),
        item(
            event="pre_tool_use",
            reject=True,
            reject_on_nonzero=True,
            action=dict(type="command", command="ok"),
        ),
        item(**{"if": "tool =~ /[/"}),
        item(**{"if": "tool == a || tool == b && tool == c"}),
        item(action={"type": "bad"}),
        item(action=[]),
        item(action=dict(type="prompt", message="p", prompt="p")),
        item(action=dict(type="agent", prompt=" ")),
        item(action=dict(type="agent", message="x", timeout=-1)),
        item(action=dict(type="command", command="x", timeout=True)),
        *[
            item(action={"type": "http", "url": "https://example.invalid", **kw})
            for kw in [
                {"url": "file:///x"},
                {"method": "postx"},
                {"headers": {"key": 4}},
                {"body": True},
            ]
        ],
    ]
    valid = [
        item(
            event="pre_tool_use",
            reject_on_nonzero=True,
            action={"type": "command", "command": "true"},
        ),
        item(action=dict(type="agent", message="x"), **{"if": False}),
        item(
            action=dict(
                type="http", method="get", url="https://example.invalid", headers={"X": "V"}
            )
        ),
    ]
    files[1].write_text(yaml.safe_dump({"hooks": invalid + valid}))
    result = load(tmp_path)
    assert len(result.warnings) == len(invalid)
    cmd, agent, http = result.hooks
    assert cmd.action.reject_on_nonzero
    assert agent.condition.constant is False
    assert http.action.method == "GET" and http.action.headers == (("X", "V"),)
