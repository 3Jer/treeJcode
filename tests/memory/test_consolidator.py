import json

from treejcode.llm.base import ErrorEvent, MessageDoneEvent, ToolUseEvent
from treejcode.llm.fake import FakeLLMClient
from treejcode.tools import ToolContext


async def seed(store):
    from treejcode.memory import MemoryEntry

    await store.upsert(
        MemoryEntry(
            filename="old.md", name="Old", description="test", body="old memory", type="user"
        )
    )


def sessions(store):
    from treejcode.config import SessionConfig
    from treejcode.session import SessionManager

    return SessionManager(
        store.cwd, store.security_config, SessionConfig(), clock=lambda: 200000000
    )


async def test_gates(store):
    from treejcode.memory.consolidator import ConsolidationLock, MemoryConsolidator

    now = 200000000
    manager = sessions(store)
    client = FakeLLMClient()
    worker = MemoryConsolidator(client, store, manager, clock=lambda: now)
    assert not await worker.should_run()
    await seed(store)
    store.config.consolidation_enabled = False
    assert not await worker.should_run()
    store.config.consolidation_enabled = True
    state = store.memory_dir / ".consolidate.state.json"
    state.write_text(json.dumps({"last_consolidated_at_ms": now - 86400000 + 1}))
    for _ in range(4):
        await manager.create_session()
    assert not await worker.should_run()
    now += 1
    assert not await worker.should_run()
    await manager.create_session()
    now += 599999
    assert not await worker.should_run()
    now += 1
    path = store.memory_dir / ".consolidate.lock"
    lock = ConsolidationLock(path)
    assert lock.acquire(now)
    try:
        assert json.loads(path.read_text())["started_at_ms"] == now
        assert not ConsolidationLock(path).acquire(now + 4000000)
        assert not (await worker.run()).changed
        assert not client.requests
    finally:
        lock.release()
    now += 600000
    assert await worker.should_run()


async def test_jail(store):
    from treejcode.memory.jail import create_jailed_registry

    await seed(store)
    registry = create_jailed_registry(store)
    assert {t.name for t in registry.list_tools()} == {
        "ReadFile",
        "WriteFile",
        "EditFile",
        "Grep",
        "Glob",
        "DeleteMemoryFile",
    }
    ctx = ToolContext(store.cwd)
    source = store.cwd / "source.py"
    source.write_text("private")
    (store.memory_dir / "link.md").symlink_to(source)
    active = await sessions(store).create_session()

    async def run(name, path, **params):
        return await registry.execute(name, dict(path=str(path), **params), ctx)

    for path in (source, store.memory_dir / "link.md"):
        assert (await run("ReadFile", path)).is_error
        assert (await run("Grep", path, pattern="private")).is_error
    for path in (
        source,
        active.path,
        store.memory_dir / "link.md",
        store.memory_dir / ".consolidate.lock",
        store.memory_dir / "nested" / "x.md",
    ):
        assert (await run("WriteFile", path, content="no")).is_error
        assert (await run("EditFile", path, old_string="private", new_string="no")).is_error
        assert (await run("DeleteMemoryFile", path)).is_error
    assert (await run("DeleteMemoryFile", store.index_path)).is_error
    assert (await run("Glob", store.memory_dir, pattern="../../*.py")).is_error
    for path in (active.path, store.index_path):
        assert not (await run("ReadFile", path)).is_error
        assert path.name in (await run("Glob", path.parent, pattern="*")).content
        assert path.name in (await run("Grep", path.parent, pattern=".")).content
    assert "private" not in (await run("Grep", store.memory_dir, pattern="private")).content
    assert not (
        await run(
            "EditFile", store.memory_dir / "old.md", old_string="old memory", new_string="new"
        )
    ).is_error
    assert source.read_text() == "private"


async def test_worker(store):
    from treejcode.memory import MemoryEntry
    from treejcode.memory.consolidator import MemoryConsolidator

    await seed(store)
    manager = sessions(store)
    await manager.create_session()
    store.config.consolidation_min_sessions = 1
    store.config.consolidation_scan_throttle_minutes = 0
    entry = MemoryEntry(
        filename="new.md", name="New", description="merged", type="user", body="combined"
    )
    client = FakeLLMClient(
        [
            [ErrorEvent(message="offline failure")],
            [
                ToolUseEvent(
                    id="w",
                    name="WriteFile",
                    input={"path": ".treejcode/memory/new.md", "content": entry.markdown()},
                ),
                ToolUseEvent(
                    id="d",
                    block_index=1,
                    name="DeleteMemoryFile",
                    input={"path": ".treejcode/memory/old.md"},
                ),
                MessageDoneEvent(stop_reason="tool_use"),
            ],
            [MessageDoneEvent()],
        ]
    )
    worker = MemoryConsolidator(client, store, manager, clock=lambda: 200000000)
    state = store.memory_dir / ".consolidate.state.json"
    assert (await worker.run()).error and not state.exists()
    result = await worker.run()
    assert result.added == ("new.md",) and result.deleted == ("old.md",)
    assert "new.md" in store.index_path.read_text() and "old.md" not in store.index_path.read_text()
    assert json.loads(state.read_text())["last_consolidated_at_ms"] == 200000000
    assert len(client.requests) == 3 and not client.closed
    assert "1970-01-03" in client.requests[1].messages[0].text_content()
    assert not await worker.should_run()


async def test_background_notice_only_on_change(store):
    import asyncio

    from treejcode.core import AgentLoop
    from treejcode.memory import MemoryCoordinator
    from treejcode.session.manager import ConversationManager
    from treejcode.tools import ToolRegistry

    await seed(store)
    manager = sessions(store)
    active = await manager.create_session()
    store.config.consolidation_min_sessions = 1
    store.config.auto_memory_enabled = False
    client = FakeLLMClient(
        [
            [MessageDoneEvent()],
            [
                ToolUseEvent(
                    id="d", name="DeleteMemoryFile", input={"path": ".treejcode/memory/old.md"}
                ),
                MessageDoneEvent(stop_reason="tool_use"),
            ],
            [MessageDoneEvent()],
        ]
    )
    notices = asyncio.Queue()
    agent = AgentLoop(
        client,
        ConversationManager(),
        ToolRegistry(),
        ToolContext(store.cwd),
        security_config=store.security_config,
        active_session=active,
        memory_coordinator=MemoryCoordinator(client, store, manager, clock=lambda: 200000000),
        on_background_event=notices.put_nowait,
    )
    events = [event async for event in agent.run("main question")]
    assert events[-1].finish_reason == "completed"
    notice = await asyncio.wait_for(notices.get(), 3)
    assert notice.source == "consolidation" and notice.deleted == ("old.md",)
    assert len(agent.conversation.messages) == 2
    assert (
        "DeleteMemoryFile" not in active.path.read_text()
        and "memory_updated" not in active.path.read_text()
    )
    await agent.aclose()


async def test_cross_process_lock_and_should_run(store):
    import asyncio
    import sys

    from treejcode.memory.consolidator import MemoryConsolidator

    await seed(store)
    manager = sessions(store)
    await manager.create_session()
    store.config.consolidation_min_sessions = 1
    store.config.consolidation_scan_throttle_minutes = 0
    worker = MemoryConsolidator(FakeLLMClient(), store, manager, clock=lambda: 200000000)
    script = """import sys
from pathlib import Path
from treejcode.memory.consolidator import ConsolidationLock
lock=ConsolidationLock(Path(sys.argv[1]))
assert lock.acquire(1)
print("ready",flush=True)
sys.stdin.readline()
"""
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        script,
        str(store.memory_dir / ".consolidate.lock"),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        assert await asyncio.wait_for(proc.stdout.readline(), 5) == b"ready\n"
        assert not await worker.should_run()
    finally:
        proc.stdin.close()
        await asyncio.wait_for(proc.wait(), 5)
    assert await worker.should_run()


async def test_failed_worker_repairs_index_without_cooldown(store):
    from treejcode.memory.consolidator import MemoryConsolidator

    await seed(store)
    manager = sessions(store)
    await manager.create_session()
    store.config.consolidation_min_sessions = 1
    client = FakeLLMClient(
        [
            [
                ToolUseEvent(
                    id="delete", name="DeleteMemoryFile", input={"path": ".treejcode/memory/old.md"}
                ),
                MessageDoneEvent(stop_reason="tool_use"),
            ],
            [ErrorEvent(message="interrupted")],
        ]
    )
    result = await MemoryConsolidator(client, store, manager, clock=lambda: 200000000).run()
    assert result.error and result.deleted == ("old.md",)
    assert "old.md" not in store.index_path.read_text()
    assert not (store.memory_dir / ".consolidate.state.json").exists()


async def test_hardlink_boundary(store):
    from treejcode.memory.consolidator import ConsolidationLock
    from treejcode.memory.jail import create_jailed_registry

    await seed(store)
    source = store.cwd / "private.py"
    source.write_text("sensitive data")
    lock_path = store.memory_dir / ".consolidate.lock"
    lock_path.hardlink_to(source)
    lock = ConsolidationLock(lock_path)
    try:
        assert not lock.acquire(200000000)
    finally:
        lock.release()
    assert source.read_text() == "sensitive data"
    registry = create_jailed_registry(store)
    ctx = ToolContext(store.cwd)
    linked = store.memory_dir / "linked.md"
    linked.hardlink_to(source)
    assert (await registry.execute("ReadFile", {"path": str(linked)}, ctx)).is_error
    result = await registry.execute(
        "Grep", {"path": str(store.memory_dir), "pattern": "sensitive"}, ctx
    )
    assert "sensitive data" not in result.content
