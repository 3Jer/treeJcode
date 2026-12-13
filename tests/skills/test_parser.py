import pytest

from treejcode.config import AppConfig


def test_skill_config(isolated_config, monkeypatch):
    monkeypatch.setenv("TREEJCODE_API_KEY", "offline")
    monkeypatch.setenv("TREEJCODE_SKILLS_ENABLED", "0")
    monkeypatch.setenv("TREEJCODE_SKILL_FORK_MAX_ITERATIONS", "3")
    skills = AppConfig.from_env().skills
    assert not skills.enabled and skills.fork_max_iterations == 3


def metadata(tmp_path, text):
    from treejcode.config import SkillConfig
    from treejcode.skills.parser import load_skill_metadata

    path = tmp_path / "a.md"
    path.write_bytes(text.encode())
    return load_skill_metadata(
        path,
        "project",
        base_dir=tmp_path,
        is_directory=False,
        config=SkillConfig(max_description_chars=32),
    )


@pytest.mark.parametrize("key", ["allowedTools", "allowed_tools"])
def test_frontmatter(tmp_path, key):
    from treejcode.config import SkillConfig
    from treejcode.skills.parser import read_skill_body

    meta = metadata(
        tmp_path,
        "\ufeff---  \r\nname: ok\r\ndescription: hello    world\r\nmode: fork\r\n"
        f"{key}: [ReadFile, ReadFile]\r\nmodel: ' mini '\r\n---\r\n" + "界" * 500,
    )
    assert meta.allowed_tools == ("ReadFile",)
    assert (meta.mode, meta.model, meta.description) == ("fork", "mini", "hello world")
    body, cut = read_skill_body(meta, config=SkillConfig(max_body_bytes=1024))
    assert cut and body == "界" * 341 + "\n\n[Skill body truncated at 1024 bytes]"


def test_minimal(tmp_path):
    meta = metadata(tmp_path, "---\nname: ok\ndescription: " + "x" * 80 + "\n---")
    assert meta.mode == "inline" and meta.allowed_tools is None
    assert meta.description == "x" * 31 + "…"
    assert (
        metadata(tmp_path, "---\nname: ok\ndescription: d\nallowedTools: []\n---").allowed_tools
        == ()
    )


@pytest.mark.parametrize(
    "raw",
    [
        "no header",
        "---\nname: ok",
        "---\n[\n---",
        "---\n[]\n---",
        *[f"---\nname: {name}\ndescription: ok\n---" for name in ("A", "a b", "a/b", "a" * 65)],
        "---\nname: a\ndescription: '  '\n---",
        *[
            f"---\nname: a\ndescription: ok\n{line}\n---"
            for line in (
                "mode: bad",
                "allowedTools: ReadFile",
                "allowed_tools: [1]",
                "model: ''",
                "allowedTools: []\nallowed_tools: []",
            )
        ],
        "---\nname: ok\ndescription: d\n---\n" + "x" * 1048576,
    ],
    ids=lambda s: s[:40],
)
def test_invalid(tmp_path, raw):
    from treejcode.skills import SkillError

    with pytest.raises(SkillError):
        metadata(tmp_path, raw)
