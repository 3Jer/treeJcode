import pytest

from treejcode.security.models import SecurityConfig
from treejcode.tools import ToolContext, ToolRegistry, setup_default_tools


@pytest.fixture
def policy(tmp_path, monkeypatch):
    cwd = tmp_path / "project"
    cwd.mkdir()
    temp_root = tmp_path / "scratch"
    temp_root.mkdir()
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(temp_root))
    config = SecurityConfig(global_config_dir=tmp_path / "global", sandbox_mode="off")
    return setup_default_tools(ToolRegistry()), ToolContext(cwd), config
