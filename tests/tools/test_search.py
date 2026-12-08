import os

import pytest

from treejcode.tools import ToolContext, ToolRegistry, builtins


@pytest.fixture
def search(tmp_path):
    async def run(name, **arguments):
        registry = ToolRegistry()
        registry.register(builtins.create_glob())
        registry.register(builtins.create_grep())
        return await registry.execute(name, arguments, ToolContext(cwd=tmp_path))

    return run


async def test_glob_searches_recursively_filters_and_sorts(tmp_path, search):
    base = tmp_path / "src"
    base.mkdir()
    for name, timestamp in [("z.py", 1_000), ("a.py", 1_000), ("nested/b.py", 2_000)]:
        path = base / name
        path.parent.mkdir(exist_ok=True)
        path.touch()
        os.utime(path, (timestamp, timestamp))
    for name in (
        ".git",
        ".venv",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "dir.py",
    ):
        directory = base / name
        directory.mkdir()
        if name != "dir.py":
            (directory / "ignored.py").touch()
    result = await search("Glob", path="src", pattern="**/*.py")
    assert result.content.splitlines() == ["nested/b.py", "a.py", "z.py"]
    assert result.metadata == {"total_matches": 3, "returned": 3, "truncated": False}


async def test_glob_caps_output_and_reports_total(tmp_path, search):
    for index in range(202):
        (tmp_path / f"{index:03d}.txt").touch()
    result = await search("Glob", pattern="*.txt")
    assert len(result.content.splitlines()) == 201
    assert "truncat" in result.content.lower()
    assert result.metadata == {"total_matches": 202, "returned": 200, "truncated": True}


async def test_glob_reports_missing_directory_and_empty_results(tmp_path, search):
    (tmp_path / "file").touch()
    for path in ("missing", "file"):
        assert (await search("Glob", pattern="*", path=path)).is_error
    result = await search("Glob", pattern="*.py")
    assert result.content == "No files matched pattern '*.py'."


async def test_grep_filters_ignored_binary_and_case_and_supports_single_file(tmp_path, search):
    (tmp_path / "a.py").write_text("first\nValue=12\nvalue=23\n", encoding="utf-8")
    sub = tmp_path / "src"
    sub.mkdir()
    (sub / "b.py").write_text("value=34\n", encoding="utf-8")
    (tmp_path / "data.txt").write_text("value=99\n", encoding="utf-8")
    (tmp_path / "binary.py").write_bytes(b"\x00value=98\n")
    for name in (".git", ".venv", "node_modules", "__pycache__"):
        directory = sub / name
        directory.mkdir()
        (directory / "ignored.py").write_text("value=97\n", encoding="utf-8")
    result = await search("Grep", pattern=r"value=\d+", include="*.py")
    assert result.content.splitlines() == ["a.py:3:value=23", "src/b.py:1:value=34"]
    result = await search(
        "Grep", pattern=r"value=\d+", path=str(tmp_path / "a.py"), case_sensitive=False
    )
    assert result.content.splitlines() == ["a.py:2:Value=12", "a.py:3:value=23"]
    assert result.metadata == {"total_matches": 2, "returned": 2, "truncated": False}


async def test_grep_caps_hits_and_truncates_long_matched_lines(tmp_path, search):
    (tmp_path / "data").write_text(("match" + "a" * 600 + "\n") * 103, encoding="utf-8")
    result = await search("Grep", pattern="match")
    assert result.content.splitlines()[0] == f"data:1:match{'a' * 495}... [truncated]"
    assert len(result.content.splitlines()) == 101
    assert "truncat" in result.content.splitlines()[-1].lower()
    assert result.metadata == {"total_matches": 103, "returned": 100, "truncated": True}


async def test_grep_reports_invalid_regex_missing_path_and_no_matches(search):
    invalid = await search("Grep", pattern="[")
    assert invalid.is_error and "regex" in invalid.content
    assert (await search("Grep", pattern="abc", path="missing")).is_error
    assert (await search("Grep", pattern="abc")).content == "No matches found."
