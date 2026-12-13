async def test_snapshot(store):
    from treejcode.core.prompt import PromptContext
    from treejcode.memory import MemoryPromptProvider

    provider = MemoryPromptProvider(store)
    context = PromptContext(store.cwd, "default", "plan.md", 1)
    path = store.cwd / "AGENTS.md"
    path.write_text("old")
    store.memory_dir.mkdir(parents=True)
    index = store.memory_dir / "MEMORY.md"
    index.write_text("first")
    await provider.refresh()
    old = provider.get_reminders(context)
    assert all(item.placement == "prefix" for item in old)
    text = " ".join(i.content for i in old)
    assert "old" in text and "first" in text and "ReadFile" in text
    path.write_text("new")
    index.write_text("second")
    assert provider.get_reminders(context) == old
    await provider.refresh()
    text = " ".join(i.content for i in provider.get_reminders(context))
    assert "new" in text and "second" in text
