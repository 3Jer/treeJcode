import asyncio

import pytest


def entry(filename="note.md", body="正文"):
    from treejcode.memory import MemoryEntry

    return MemoryEntry(
        filename=filename, name="偏好", description="多行\n描述", type="feedback", body=body
    )


async def test_atomic(store, monkeypatch):
    await store.upsert(entry())
    assert await store.read("note.md") == entry()
    assert (await store.load_index_for_prompt()).strip() == "- [偏好](note.md) — 多行 描述"
    for bad in ("..", "a/b.md", "A.md", "memory.md", "MEMORY.md", "bad!.md", "x" * 65 + ".md"):
        with pytest.raises(ValueError):
            await store.upsert(entry(bad))

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr("os.replace", fail)
    with pytest.raises(OSError):
        await store.upsert(entry(body="replacement"))
    assert await store.read("note.md") == entry()
    assert not list(store.memory_dir.glob(".mem-*"))


async def test_index(store):
    await store.upsert(entry())
    path = store.memory_dir / "MEMORY.md"
    path.write_text("较长的索引" * 25 + "\n" + ("界" * 140 + "\n") * 200)
    text = await store.load_index_for_prompt()
    assert len(text.encode()) <= 25000 and "truncated" in text
    path.write_text("simple\n" * 205)
    text = await store.load_index_for_prompt()
    assert len(text.splitlines()) <= 200 and "truncated" in text
    notes = [entry(f"{i}.md").model_copy(update={"description": "字" * 500}) for i in range(8)]
    await asyncio.gather(*(store.upsert(note) for note in notes))
    lines = path.read_text().splitlines()
    assert len(lines) == 9 and max(map(len, lines)) == 150


async def test_store_ignores_symlinks(tmp_path, store):
    store.memory_dir.mkdir(parents=True)
    secret = tmp_path / "outside"
    secret.write_text("secret")
    (store.memory_dir / "MEMORY.md").symlink_to(secret)
    assert not await store.load_index_for_prompt()
    await store.upsert(entry())
    assert secret.read_text() == "secret"
