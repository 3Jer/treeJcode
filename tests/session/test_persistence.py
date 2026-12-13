import re

import pytest

from treejcode.config import SecurityConfig
from treejcode.session.models import (
    Message,
    ThinkingBlock,
    TokenUsage,
    ToolResultBlock,
    ToolUseBlock,
)


async def test_lifecycle(tmp_path):
    from treejcode.config import SessionConfig
    from treejcode.session import InvalidSessionIdError, SessionManager

    now = 0
    manager = SessionManager(tmp_path, SecurityConfig(), SessionConfig(), clock=lambda: now)
    first = await manager.create_session(provider="fake")
    assert re.fullmatch("19700101-000000-[0-9a-f]{4}", first.session_id)
    await first.append_message(Message.user_text("old"))
    old = await manager.create_session()
    now = 31 * 86400000
    new = await manager.create_session()
    await new.append_message(Message.user_text("新" * 90))
    latest, recovered = await manager.resume_session()
    assert latest.session_id == new.session_id and not recovered.is_stale
    rows = await manager.list_sessions()
    assert rows[0].preview == "新" * 80 and rows[0].message_count == 1
    assert await manager.count_sessions_since(1) == 1
    for bad in ["../a", "", first.session_id + "\n", "20000101-010101-ABCD"]:
        for op in [manager.resume_session, manager.delete_session]:
            with pytest.raises(InvalidSessionIdError):
                await op(bad)
    assert await manager.cleanup_expired(keep_session_id=first.session_id) == [old.session_id]
    assert (await manager.resume_session(first.session_id))[1].is_stale
    assert await manager.delete_session(first.session_id)
    assert not await manager.delete_session(first.session_id)
    now *= 3
    assert (
        await SessionManager(
            tmp_path, SecurityConfig(), SessionConfig(retention_days=0), clock=lambda: now
        ).cleanup_expired()
        == []
    )


async def test_replay(tmp_path):
    from treejcode.config import SessionConfig
    from treejcode.session import SessionManager

    manager = SessionManager(tmp_path, SecurityConfig(), SessionConfig(), clock=lambda: 123)
    active = await manager.create_session()
    await active.append_message(Message.user_text("original"))
    await active.append_message(Message.assistant_text("reply"), usage=TokenUsage(input_tokens=8))
    history = [Message.user_text("summary"), Message.assistant_text("ok")]
    await active.append_compaction("auto", "llm_summary", history)
    await active.append_message(Message.user_text("aborted"))
    await active.append_rollback()
    for message in [
        Message.user_text("call"),
        Message(
            role="assistant",
            content=[
                ThinkingBlock(thinking="thought", signature="signed"),
                ToolUseBlock(id="a", name="ReadFile", input={"path": "a"}),
            ],
        ),
        Message.tool_results([ToolResultBlock(tool_use_id="a", content="data")]),
        Message.assistant_text("done"),
    ]:
        history.append(message)
        await active.append_message(message, usage=TokenUsage(output_tokens=1))
    recovered = (await manager.resume_session())[1]
    assert list(recovered.messages) == history
    assert recovered.total_usage == TokenUsage(input_tokens=8, output_tokens=4)
    assert recovered.last_active_ms == recovered.created_at_ms == 123
    assert (await manager.list_sessions())[0].preview == "original"


async def test_preserve_partial_thinking_in_log_and_snapshot(tmp_path):
    from treejcode.config import SessionConfig
    from treejcode.session import SessionManager

    manager = SessionManager(tmp_path, SecurityConfig(), SessionConfig())
    active = await manager.create_session()
    history = [
        Message.user_text("question"),
        Message(
            role="assistant",
            content=[
                ThinkingBlock(thinking="interrupted", is_partial=True),
            ],
        ),
    ]
    for msg in history:
        await active.append_message(msg)
    assert (await manager.resume_session())[1].messages == tuple(history)
    await active.append_compaction("manual", "llm_summary", history)
    assert (await manager.resume_session())[1].messages == tuple(history)
    assert "is_partial" not in history[-1].model_dump_json()


async def test_unusable_session_directory_fails_promptly(tmp_path):
    import asyncio

    from treejcode.config import SessionConfig
    from treejcode.session import SessionManager

    manager = SessionManager(tmp_path, SecurityConfig(), SessionConfig())
    manager.sessions_dir.parent.mkdir()
    manager.sessions_dir.write_text("occupied")
    with pytest.raises(FileExistsError):
        await asyncio.wait_for(manager.create_session(), timeout=1)


async def test_session_does_not_append_to_replaced_hardlink(tmp_path):
    from treejcode.config import SessionConfig
    from treejcode.session import SessionManager

    active = await SessionManager(tmp_path, SecurityConfig(), SessionConfig()).create_session()
    source = tmp_path / "private.py"
    source.write_text("protected")
    active.path.unlink()
    active.path.hardlink_to(source)
    with pytest.raises(OSError):
        await active.append_message(Message.user_text("no"))
    assert source.read_text() == "protected"


async def test_repeated_cancellation_drains_disk_write():
    import asyncio
    import threading

    from treejcode._disk import finish_io

    loop = asyncio.get_running_loop()
    writing = asyncio.Event()
    release = threading.Event()
    done = threading.Event()

    def operation():
        loop.call_soon_threadsafe(writing.set)
        release.wait(3)
        done.set()

    job = asyncio.create_task(finish_io(operation))
    try:
        await asyncio.wait_for(writing.wait(), 1)
        job.cancel()
        await asyncio.sleep(0)
        job.cancel()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not job.done()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await job
    assert done.is_set()
