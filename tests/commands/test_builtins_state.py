import re

import pytest

from treejcode.session.models import Message


async def test_session_flow(dispatch, persisted, client, ui):
    sid = persisted.session_id
    info = await dispatch("/session", target=persisted)
    assert sid in info and "enabled" in info and f"{sid}.jsonl" in info
    listing = await dispatch("/session list", target=persisted)
    assert "*" in listing and sid in listing and "UTC" in listing
    assert "active session" in await dispatch(f"/session delete {sid}", target=persisted)
    assert await dispatch("/resume", target=persisted) == "用法：/resume <session_id>"
    assert "用法" in await dispatch("/session resume", target=persisted)
    assert "用法" in await dispatch("/session delete", target=persisted)
    for invalid in ("../invalid", "20000101-010101-abcd"):
        await dispatch(f"/resume {invalid}", target=persisted)
        assert ui.notices[-1][1] == "warning"
        assert persisted.session_id == sid and not ui.actions
    await dispatch("/clear", target=persisted)
    other = persisted.session_id
    for prefix, target in (("/session resume", sid), ("/resume", other)):
        text = await dispatch(f"{prefix} {target}", target=persisted)
        assert target in text and persisted.session_id == target
        assert ui.actions[-2:] == ["sync", "refresh"]
    assert "已删除" in await dispatch(f"/session delete {sid}", target=persisted)
    assert "未找到" in await dispatch(f"/session delete {sid}", target=persisted)
    assert not client.requests


async def test_ephemeral_and_disabled(dispatch, agent, client):
    assert "disabled" in await dispatch("/session")
    for cmd in ("/session list", "/session delete some", "/resume some"):
        assert "--no-session" in await dispatch(cmd)
    assert "Memory system is disabled" in await dispatch("/memory")
    agent.conversation.restore_messages([Message.user_text("hello"), Message.assistant_text("ok")])
    await dispatch("/clear")
    assert not agent.conversation.messages and not client.requests


@pytest.mark.parametrize(
    ("args", "kind", "body"),
    [
        ("我喜欢喝茶", "user", "我喜欢喝茶"),
        ("feedback 不要 mock 数据库\n第二行", "feedback", "不要 mock 数据库\n第二行"),
        ("project", "user", "project"),
        ("reference See  HTTP_2", "reference", "See  HTTP_2"),
    ],
)
async def test_manual_memory(dispatch, persisted, ui, client, tmp_path, args, kind, body):
    assert "暂无" in await dispatch("/memory", target=persisted)
    notice = await dispatch(f"/memory add {args}", target=persisted)
    (entry,) = await persisted.list_memories()
    name = entry.filename
    assert re.fullmatch(r"manual-[a-z0-9-]+-[a-f0-9]{4}\.md", name) and len(name) <= 67
    if kind == "reference":
        assert name.startswith("manual-see-http-2-") and entry.name == "See HTTP_2"
    assert name in notice and entry.body == body and entry.type == kind
    index = tmp_path / ".treejcode" / "memory" / "MEMORY.md"
    assert name in index.read_text()
    assert name in await dispatch("/memory list", target=persisted)
    assert body in await dispatch(f"/memory show {name}", target=persisted)
    assert "防止误删" in await dispatch("/memory clear", target=persisted)
    assert ui.notices[-1][1] == "warning" and await persisted.read_memory(name) == entry
    assert "已删除" in await dispatch(f"/memory delete {name}", target=persisted)
    assert name not in index.read_text() and not await persisted.list_memories()
    assert not client.requests


@pytest.mark.parametrize("args", ["add", "show", "delete", "rm ../test.md", "read MEMORY.md"])
async def test_memory_bad_args(dispatch, persisted, args):
    text = await dispatch(f"/memory {args}", target=persisted)
    assert "用法" in text or "Invalid memory filename" in text


async def test_memory_add_retries_a_filename_collision(dispatch, persisted, monkeypatch):
    suffixes = iter(("abcd", "abcd", "1234"))
    monkeypatch.setattr(
        "treejcode.commands.builtins.state_cmds.secrets.token_hex", lambda n: next(suffixes)
    )
    await dispatch("/memory add Tea\nfirst", target=persisted)
    await dispatch("/memory add Tea\nsecond", target=persisted)
    assert {e.body for e in await persisted.list_memories()} == {"Tea\nfirst", "Tea\nsecond"}


async def test_manual_memory_when_automatic_injection_is_disabled(dispatch, persisted, client):
    persisted._memory.prompt_provider.store.config.auto_memory_enabled = False
    notice = await dispatch("/memory add 我喜欢喝茶", target=persisted)
    assert "已保存" in notice and "已关闭" in notice and "下轮对话即生效" not in notice
    assert len(await persisted.list_memories()) == 1 and not client.requests
