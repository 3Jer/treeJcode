import json

import pytest

from treejcode.multiagent.team.models import TeamError


async def test_routing(tmp_path):
    from treejcode.multiagent.team.message_bus import TeamMessageBus

    path = tmp_path / "events.jsonl"
    bus = TeamMessageBus(path, max_message_chars=5)
    with pytest.raises(TeamError):
        await bus.send("lead", "*", "hey")
    a = bus.register("a")
    b = bus.register("b")
    for to, text in [("*", "hey"), ("a", "hey"), ("c", "hey"), ("b", " "), ("b", "123456")]:
        with pytest.raises(TeamError):
            await bus.send("a", to, text)
    await bus.send("a", "b", "hi")
    assert b.is_set() and not a.is_set()
    await bus.send("lead", "*", "go")
    assert a.is_set()
    assert [m.content for m in bus.take_all_unread("b")] == ["hi", "go"]
    assert not b.is_set() and not bus.peek_unread("b")
    assert [json.loads(line)["recipient"] for line in path.read_text().splitlines()] == [
        "b",
        "a",
        "b",
    ]
    bus.unregister("b")
    with pytest.raises(TeamError):
        await bus.send("a", "b", "hey")


async def test_reminder_ack_only_injected(tmp_path):
    from treejcode.multiagent.team.message_bus import TeamMessageBus
    from treejcode.multiagent.team.provider import TeammateReminderProvider

    target = tmp_path / "target"
    target.touch()
    path = tmp_path / "audit"
    path.symlink_to(target)
    bus = TeamMessageBus(path)
    bus.register("alice")
    provider = TeammateReminderProvider("demo", "alice", bus)
    await bus.send("lead", "alice", "<hello>")
    items = provider.get_reminders(None)
    assert "&lt;hello&gt;" in items[-1].content and "SendMessage" in items[0].content
    await bus.send("lead", "alice", "later")
    provider.acknowledge_injected()
    assert [m.content for m in bus.peek_unread("alice")] == ["later"]
    assert not target.read_text()
