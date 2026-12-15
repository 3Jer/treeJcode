import asyncio

import pytest

from treejcode.config import SecurityConfig, TeamConfig
from treejcode.multiagent.models import SubAgentOutcome
from treejcode.session.models import TokenUsage


class ControlledSession:
    def __init__(self, spec):
        self.spec = spec
        self.total_usage = TokenUsage()
        self.prompts = asyncio.Queue()
        self.finish = asyncio.Queue()
        self.closed = False

    async def run_turn(self, prompt, *, cancel_event):
        self.prompts.put_nowait(prompt)
        text = await self.finish.get()
        if isinstance(text, Exception):
            raise text
        self.total_usage += TokenUsage(
            input_tokens=2,
            output_tokens=3,
            cache_read_input_tokens=4,
            cache_creation_input_tokens=5,
        )
        return SubAgentOutcome(
            "id", "general-purpose", "test", "completed", text, "end_turn", 2, self.total_usage
        )

    async def aclose(self):
        self.closed = True


class Runner:
    def __init__(self):
        self.children = {}
        self.events = []
        self.usage = []

    def create_teammate_session(self, spec):
        self.children[spec.member_name] = child = ControlledSession(spec)
        return child


@pytest.fixture
async def team(tmp_path, isolated_config):
    from treejcode.multiagent.team import TeamManager

    runner = Runner()
    manager = TeamManager(
        tmp_path,
        SecurityConfig(),
        TeamConfig(max_wakes_per_teammate=1, drain_timeout_seconds=0.05, max_teammates=2),
        runner,
        on_event=runner.events.append,
        on_usage=runner.usage.append,
    )
    await manager.create_team("demo")
    async with asyncio.timeout(5):
        try:
            yield manager, runner
        finally:
            await manager.aclose()
