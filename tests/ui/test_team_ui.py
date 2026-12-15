import asyncio

from test_app import _agent, _send, _status, _transcript

from multiagent.test_integration import answer, calls
from treejcode.llm.fake import FakeLLMClient
from treejcode.ui.app import TreeJCodeApp
from treejcode.ui.widgets import ChatInput


async def test_team_notifications(tmp_path):
    started = asyncio.Event()
    release = asyncio.Event()

    async def hold():
        started.set()
        await release.wait()
        for event in calls(("SendMessage", dict(to="lead", message="report here"))):
            yield event

    client = FakeLLMClient(
        [
            calls(("TeamCreate", dict(name="demo"))),
            answer("ready"),
            hold(),
            answer("all done"),
            answer("received"),
        ]
    )
    agent = _agent(client, tmp_path)
    app = TreeJCodeApp(agent)
    async with app.run_test() as pilot:
        await _send(pilot, "start")
        await pilot.pause()
        assert "Team: demo" in _status(pilot)
        m = agent.team_manager
        await m.board.create_task(title="check")
        await m.spawn("alice", "work")
        await asyncio.wait_for(started.wait(), 2)
        assert "1w/0i" in _status(pilot)
        area = app.query_one(ChatInput)
        area.load_text("draft")
        release.set()
        await pilot.pause()
        assert "report here" in _transcript(pilot) and "alice" in _transcript(pilot)
        assert "0w/1i" in _status(pilot) and "T 0/1" in _status(pilot)
        assert area.text == "draft" and not area.read_only and len(client.requests) == 4
        await _send(pilot, "continue")
        await pilot.pause()
        assert "report here" in str(client.requests[-1].messages)
        await _send(pilot, "/clear")
        await pilot.pause()
        assert "Team:" not in _status(pilot) and not m.info
