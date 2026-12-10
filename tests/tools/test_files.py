import pytest

from treejcode.tools import ToolContext, ToolRegistry, builtins


@pytest.fixture
def run_tool(tmp_path):
    async def run(name, **arguments):
        registry = ToolRegistry()
        for factory in (
            builtins.create_read_file,
            builtins.create_write_file,
            builtins.create_edit_file,
        ):
            registry.register(factory())
        return await registry.execute(name, arguments, ToolContext(cwd=tmp_path))

    return run


async def test_read_numbered_lines_with_pagination_and_truncation(tmp_path, run_tool):
    path = tmp_path / "data.txt"
    path.write_text(f"first\n{'a' * 2100}\nthird\nfourth\n", encoding="utf-8")
    result = await run_tool("ReadFile", path=str(path), offset=2, limit=2)
    assert not result.is_error
    lines = result.content.splitlines()
    assert lines[0] == f"2: {'a' * 2000}... [truncated]"
    assert lines[1] == "3: third"
    assert "offset=4" in lines[2]
    assert result.metadata == {
        "path": str(path),
        "total_lines": 4,
        "start_line": 2,
        "end_line": 3,
        "truncated": True,
    }
    past_end = await run_tool("ReadFile", path="data.txt", offset=5)
    assert not past_end.is_error
    assert "5" in past_end.content and "4" in past_end.content


async def test_read_defaults_to_first_200_lines(tmp_path, run_tool):
    (tmp_path / "many").write_text("x\n" * 201, encoding="utf-8")
    result = await run_tool("ReadFile", path="many")
    assert result.content.startswith("1: x\n2: x\n")
    assert "\n200: x\n" in result.content
    assert "offset=201" in result.content
    assert result.metadata["total_lines"] == 201


@pytest.mark.parametrize(
    ("filename", "detail"),
    [
        ("gone", "does not exist"),
        ("binary", "binary"),
        (".", "directory"),
    ],
)
async def test_read_explains_unreadable_path(tmp_path, run_tool, filename, detail):
    (tmp_path / "binary").write_bytes(b"\x00text")
    result = await run_tool("ReadFile", path=filename)
    assert result.is_error and detail in result.content.lower()


async def test_write_creates_parents_counts_bytes_and_overwrites(tmp_path, run_tool):
    path = tmp_path / "nested" / "more" / "data.txt"
    result = await run_tool("WriteFile", path="nested/more/data.txt", content="é\n")
    assert not result.is_error and path.read_bytes() == b"\xc3\xa9\n"
    assert result.metadata == {"path": str(path), "bytes_written": 3, "overwritten": False}
    result = await run_tool("WriteFile", path=str(path), content="x")
    assert not result.is_error and path.read_bytes() == b"x"
    assert result.metadata == {"path": str(path), "bytes_written": 1, "overwritten": True}
    result = await run_tool("WriteFile", path="nested", content="x")
    assert result.is_error and "directory" in result.content.lower()


async def test_edit_preserves_crlf_when_replacing_multiline_text(tmp_path, run_tool):
    path = tmp_path / "data.txt"
    path.write_bytes(b"a\r\nb\r\nc\r\n")
    result = await run_tool("EditFile", path="data.txt", old_string="b\nc", new_string="d\ne")
    assert not result.is_error and path.read_bytes() == b"a\r\nd\r\ne\r\n"
    assert result.metadata == {"path": str(path), "replacements": 1}


@pytest.mark.parametrize(
    ("old", "new", "detail"),
    [
        ("absent", "new", "re-read"),
        ("x", "new", "2"),
        ("", "new", "empty"),
        ("x", "x", "identical"),
    ],
)
async def test_edit_rejects_ambiguous_or_noop_changes(tmp_path, run_tool, old, new, detail):
    path = tmp_path / "data.txt"
    path.write_bytes(b"x\nx\n")
    result = await run_tool("EditFile", path="data.txt", old_string=old, new_string=new)
    assert result.is_error and detail in result.content.lower()
    assert path.read_bytes() == b"x\nx\n"


async def test_edit_replaces_all_matches_in_lf_file(tmp_path, run_tool):
    path = tmp_path / "data.txt"
    path.write_bytes(b"x\nx\n")
    result = await run_tool(
        "EditFile",
        path="data.txt",
        old_string="x",
        new_string="new",
        replace_all=True,
    )
    assert not result.is_error and path.read_bytes() == b"new\nnew\n"
    assert result.metadata["replacements"] == 2


@pytest.mark.parametrize("filename", ["gone", "binary"])
async def test_edit_rejects_missing_and_binary_files(tmp_path, run_tool, filename):
    path = tmp_path / "binary"
    path.write_bytes(b"\x00text")
    result = await run_tool("EditFile", path=filename, old_string="text", new_string="x")
    assert result.is_error and path.read_bytes() == b"\x00text"


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("WriteFile", {"content": "new contents"}),
        ("EditFile", {"old_string": "old", "new_string": "new contents"}),
    ],
)
async def test_failed_write_preserves_existing_file(
    tmp_path, run_tool, monkeypatch, name, arguments
):
    from contextlib import contextmanager
    from pathlib import Path

    path = tmp_path / "data"
    path.write_bytes(b"old")
    open_path = Path.open

    class PartialWriter:
        def __init__(self, stream):
            self.stream = stream

        def write(self, data):
            self.stream.write(data[:2])
            raise OSError("simulated short write")

    def fail_during_write(file, mode="r", *args, **kwargs):
        if file.parent != tmp_path or mode not in ("wb", "xb"):
            return open_path(file, mode, *args, **kwargs)

        @contextmanager
        def partial_writer():
            with open_path(file, mode, *args, **kwargs) as stream:
                yield PartialWriter(stream)

        return partial_writer()

    monkeypatch.setattr(Path, "open", fail_during_write)
    result = await run_tool(name, path="data", **arguments)
    assert result.is_error and "simulated short write" in result.content
    assert path.read_bytes() == b"old"
    assert sorted(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("WriteFile", {"content": "new"}),
        ("EditFile", {"old_string": "old", "new_string": "new"}),
    ],
)
async def test_cancelled_write_joins_worker_before_returning(
    tmp_path, run_tool, monkeypatch, name, arguments
):
    import asyncio
    from pathlib import Path
    from threading import Event

    destination = tmp_path / "data"
    destination.write_bytes(b"old")
    loop = asyncio.get_running_loop()
    publishing = asyncio.Event()
    published = asyncio.Event()
    release = Event()
    replace = Path.replace

    def gated_replace(source, target):
        if target != destination:
            return replace(source, target)
        loop.call_soon_threadsafe(publishing.set)
        assert release.wait(timeout=5), "test did not release the file publication"
        try:
            return replace(source, target)
        finally:
            loop.call_soon_threadsafe(published.set)

    monkeypatch.setattr(Path, "replace", gated_replace)
    task = asyncio.create_task(run_tool(name, path="data", **arguments))
    try:
        await asyncio.wait_for(publishing.wait(), timeout=2)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        assert destination.read_bytes() == b"old"
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.wait_for(published.wait(), timeout=2)

    assert task.cancelled()
    assert destination.read_bytes() == b"new"
    assert sorted(tmp_path.iterdir()) == [destination]
