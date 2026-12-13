import pytest

from treejcode.session.manager import ConversationManager
from treejcode.session.models import Message, TokenUsage, ToolResultBlock, ToolUseBlock


def calls(*ids):
    return Message(role="assistant", content=[ToolUseBlock(id=i, name="ReadFile") for i in ids])


def results(*ids):
    return Message.tool_results([ToolResultBlock(tool_use_id=i, content=i) for i in ids])


async def test_repair(tmp_path):
    from treejcode.config import SecurityConfig, SessionConfig
    from treejcode.session import SessionManager

    manager = SessionManager(tmp_path, SecurityConfig(), SessionConfig(), clock=lambda: 42)
    active = await manager.create_session()
    for msg in (
        Message.user_text("go"),
        calls("a"),
        Message.user_text("later"),
        calls("b", "c"),
        results("b", "b", "other"),
        Message.assistant_text("ok"),
        Message.user_text("again"),
        calls("d"),
    ):
        await active.append_message(msg)
    with active.path.open("ab") as f:
        f.write(b"\n{oops}\n\xff\n{unfinished")
    raw = active.path.read_bytes()
    resumed, r = await manager.resume_session()
    assert raw == active.path.read_bytes()
    assert r.corrupted_lines == 3 and r.repaired_tool_calls == 3
    assert [
        b.tool_use_id
        for m in r.messages
        for b in m.content
        if isinstance(b, ToolResultBlock) and b.is_error
    ] == ["a", "c", "d"]
    assert r.messages[-1].text_content() == "[Previous turn was interrupted]"
    cm = ConversationManager()
    cm.restore_messages(r.messages)
    cm.begin_user_turn("continue")
    await resumed.append_message(Message.user_text("continue"))
    assert (await manager.resume_session())[1].messages[-2].text_content() == "continue"


def test_projection_and_restore():
    from treejcode.session import repair_message_chain

    source = [
        Message.assistant_text("orphan"),
        results("x"),
        Message.user_text("a"),
        Message.user_text("b"),
        Message.assistant_text("x"),
        Message.assistant_text("y"),
        calls("z"),
    ]
    repaired, stats = repair_message_chain(source, for_request=True)
    assert stats.repaired_tool_calls == 1
    assert repaired[0].text_content() == "ab" and repaired[1].text_content() == "xy"
    assert repaired[-1].content[0].is_error and len(source[2].content) == 1
    cm = ConversationManager()
    cm.restore_messages(repaired, total_usage=TokenUsage(input_tokens=8))
    assert cm.total_usage.input_tokens == 8 and cm.last_usage == TokenUsage()
    with pytest.raises(ValueError):
        cm.restore_messages(repaired[:-1])
    assert cm.restore_messages([]) == () and cm.total_usage == TokenUsage()


async def test_unrenderable_timestamp_is_corrupt_not_fatal(tmp_path):
    from treejcode.config import SecurityConfig, SessionConfig
    from treejcode.session import SessionManager

    manager = SessionManager(tmp_path, SecurityConfig(), SessionConfig(), clock=lambda: 1234)
    session = await manager.create_session()
    await session.append_message(Message.user_text("question"))
    with session.path.open("a") as stream:
        stream.write('{"type":"rollback","ts":999999999999999999}\n')
    recovered = (await manager.resume_session())[1]
    assert recovered.corrupted_lines == 1 and recovered.messages[0].text_content() == "question"
    assert (await manager.list_sessions())[0].last_active_ms == 1234
