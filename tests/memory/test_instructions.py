from treejcode.config import SecurityConfig


async def load(root, **kwargs):
    from treejcode.config import MemoryConfig
    from treejcode.memory.instructions import load_instructions

    return await load_instructions(
        root, SecurityConfig(global_config_dir=root.parent / "global"), MemoryConfig(**kwargs)
    )


async def test_layers(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    glob = tmp_path / "global"
    glob.mkdir()
    (glob / "AGENTS.md").write_text("Tier1\n@../project/secret.txt")
    (root / "secret.txt").write_text("forbidden")
    (root / "AGENTS.md").write_text('Tier2\n@include "a.md"\n@./b.md\n@alice\n@property\n@x.json')
    (root / "TREEJCODE.md").write_text("legacy")
    private = root / ".treejcode"
    private.mkdir()
    (private / "notes.md").write_text("relative")
    (private / "AGENTS.md").write_text(
        "Tier3\n@notes.md\n````py\n@dataclass\n```\n@x.json\n````\n~~~\n@property\n@x.json\n~~~"
    )
    (root / "AGENTS.local.md").write_text("Tier4")
    (root / "a.md").write_text("@AGENTS.md\n@d.md")
    (root / "b.md").write_text("@include d.md")
    (root / "d.md").write_text("diamond")
    (root / "x.json").write_text("expanded")
    text = (await load(root)).text
    assert text.index("Tier1") < text.index("Tier2") < text.index("Tier3") < text.index("Tier4")
    assert "legacy" not in text and "relative" in text
    assert "project (.treejcode/AGENTS.md)" in text
    assert text.count("diamond") == text.count("expanded") == 1
    assert text.count("@x.json") == 2 and "@alice\n@property" in text
    assert "forbidden" not in text and "outside allowed root" in text
    assert text.count("already included") == 2
    assert not (await load(root, instructions_enabled=False)).text


async def test_unsafe_include(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (tmp_path / "secret").write_text("forbidden")
    (root / "link.md").symlink_to(tmp_path / "secret")
    (root / "bad.txt").write_bytes(b"bad\x00data")
    (root / "AGENTS.md").write_text("@../../etc/passwd\n@link.md\n@bad.txt\n@missing.md\n@0.md")
    for i in range(6):
        (root / f"{i}.md").write_text(f"LEVEL{i}\n@{i + 1}.md")
    result = await load(root)
    assert result.text.count("outside allowed root") == 2 and "forbidden" not in result.text
    assert "non-text" in result.text and "@include missing" in result.text
    assert "max depth exceeded" in result.text and "LEVEL5" not in result.text
    assert len(result.warnings) == 5


async def test_budget(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "AGENTS.md").write_text("字" * 10000)
    result = await load(root, max_instructions_chars=1000)
    assert result.truncated and len(result.text) <= 1000 and "truncated" in result.text


async def test_includes_do_not_read_hardlinked_outside_file(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    secret = tmp_path / "secret"
    secret.write_text("outside contents")
    (root / "notes.md").hardlink_to(secret)
    (root / "AGENTS.md").write_text("@notes.md")
    result = await load(root)
    assert "outside contents" not in result.text
    assert result.warnings


async def test_budget_prioritizes_local_instructions(tmp_path):
    (tmp_path / "AGENTS.md").write_text("shared" * 1000)
    (tmp_path / "AGENTS.local.md").write_text("local override")
    result = await load(tmp_path, max_instructions_chars=1000)
    assert result.truncated and len(result.text) <= 1000
    assert result.text.index("shared") < result.text.index("local override")


async def test_private_project_directory_cannot_escape(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (tmp_path / "AGENTS.md").write_text("outside")
    (root / ".treejcode").symlink_to(tmp_path, target_is_directory=True)
    result = await load(root)
    assert not result.text and result.warnings
