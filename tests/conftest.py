import os

import httpx
import pytest


@pytest.fixture
def isolated_config(monkeypatch, tmp_path):
    for key in tuple(os.environ):
        if key.startswith("TREEJCODE_") or key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TREEJCODE_GLOBAL_CONFIG_DIR", str(tmp_path / "global_config"))
    monkeypatch.setenv("TREEJCODE_SANDBOX_MODE", "off")


@pytest.fixture(autouse=True)
def forbid_live_http(monkeypatch):
    async def reject_request(self, request):
        pytest.fail(f"Tests must use MockTransport for HTTP requests to {request.url.host}.")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", reject_request)


@pytest.fixture
def local_mcp_server(tmp_path):
    """Install a workspace MCP fixture that only responds over its stdio pipes."""
    import json
    import sys

    project = tmp_path / ".treejcode"
    project.mkdir(exist_ok=True)
    script = tmp_path / "mock_mcp.py"
    script.write_text(
        """
import json
import sys

for line in sys.stdin:
    message = json.loads(line)
    method = message["method"]
    if method == "notifications/initialized":
        assert "id" not in message
        continue
    if method == "initialize":
        result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}}
    elif method == "tools/list":
        result = {"tools": [{
            "name": "lookup",
            "description": "Find fixture notes. " + "x" * 450,
            "inputSchema": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        }]}
    elif method == "tools/call":
        assert message["params"]["name"] == "lookup"
        query = message["params"]["arguments"]["query"]
        result = {"content": [{"type": "text", "text": f"fixture reply: {query}"}]}
    else:
        raise AssertionError(method)
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
""",
        encoding="utf-8",
    )
    settings = project / "config.yaml"
    settings.write_text(
        json.dumps(
            {
                "mcp_servers": {
                    "notes": {"command": sys.executable, "args": [str(script)]},
                    "remote": {"url": "https://example.invalid"},
                }
            }
        ),
        encoding="utf-8",
    )
    return settings


class FakeUIController:
    def __init__(self):
        self.notices = []
        self.prompts = []
        self.skills = []
        self.actions = []

    def add_system_message(self, text, *, level="info"):
        self.notices.append((text, level))

    async def clear_transcript(self):
        self.actions.append("clear")

    async def sync_transcript(self):
        self.actions.append("sync")

    def send_user_message(self, prompt, *, display_text=None):
        self.prompts.append((prompt, display_text))

    def invoke_skill(self, skill_name, args="", *, display_text=None):
        self.skills.append((skill_name, args, display_text))

    def refresh_status(self):
        self.actions.append("refresh")


@pytest.fixture
def ui():
    return FakeUIController()


@pytest.fixture
async def git_repo(tmp_path, monkeypatch):
    import asyncio

    for key in tuple(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("TREEJCODE_GLOBAL_CONFIG_DIR", str(tmp_path / "global"))

    async def git(cwd, *args):
        proc = await asyncio.create_subprocess_exec(
            "git",
            *args,
            cwd=cwd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(proc.communicate(), 10)
        assert proc.returncode == 0, err
        return out.decode().strip()

    root = tmp_path / "repo"
    root.mkdir()
    await git(root, "init", "-b", "main")
    await git(root, "config", "user.email", "test@example.invalid")
    await git(root, "config", "user.name", "test")
    (root / "shared").write_text("initial")
    await git(root, "add", "shared")
    await git(root, "commit", "-m", "base")
    return root, git
