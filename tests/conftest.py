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
