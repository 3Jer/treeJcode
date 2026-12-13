import pytest

from treejcode.core import AgentLoop
from treejcode.llm.fake import FakeLLMClient
from treejcode.security.models import SecurityConfig
from treejcode.session.manager import ConversationManager
from treejcode.tools import ToolContext, ToolRegistry


class FakeUIController:
    def __init__(self):
        self.notices = []
        self.prompts = []
        self.actions = []

    def add_system_message(self, text, *, level="info"):
        self.notices.append((text, level))

    async def clear_transcript(self):
        self.actions.append("clear")

    async def sync_transcript(self):
        self.actions.append("sync")

    def send_user_message(self, prompt, *, display_text=None):
        self.prompts.append((prompt, display_text))

    def refresh_status(self):
        self.actions.append("refresh")


@pytest.fixture
def ui():
    return FakeUIController()


@pytest.fixture
def client():
    return FakeLLMClient()


@pytest.fixture
def agent(tmp_path, client):
    return AgentLoop(
        client,
        ConversationManager(),
        ToolRegistry(),
        ToolContext(cwd=tmp_path),
        security_config=SecurityConfig(sandbox_mode="off", global_config_dir=tmp_path / "global"),
    )


@pytest.fixture
def dispatch(agent, ui):
    from treejcode import commands

    async def run(text, *, target=agent, cancel_event=None):
        dispatcher = commands.CommandDispatcher(commands.create_default_registry())
        parsed = commands.parse_command(text)
        assert parsed is not None
        await dispatcher.dispatch(parsed, agent=target, ui=ui, cancel_event=cancel_event)
        return ui.notices[-1][0] if ui.notices else ""

    return run


@pytest.fixture
async def persisted(tmp_path, client):
    from treejcode.config import MemoryConfig, SessionConfig
    from treejcode.memory import MemoryCoordinator, MemoryStore
    from treejcode.session import SessionManager

    security = SecurityConfig(sandbox_mode="off", global_config_dir=tmp_path / "global")
    manager = SessionManager(tmp_path, security, SessionConfig())
    memory = MemoryCoordinator(client, MemoryStore(tmp_path, security, MemoryConfig()))
    agent = AgentLoop(
        client,
        ConversationManager(),
        ToolRegistry(),
        ToolContext(tmp_path),
        security_config=security,
        session_manager=manager,
        memory_coordinator=memory,
    )
    await agent.new_session()
    yield agent
    await agent.aclose()
