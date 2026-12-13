import pytest


@pytest.fixture
def store(tmp_path):
    from treejcode.config import MemoryConfig, SecurityConfig
    from treejcode.memory import MemoryStore

    return MemoryStore(
        tmp_path,
        SecurityConfig(global_config_dir=tmp_path / "global", sandbox_mode="off"),
        MemoryConfig(),
    )
