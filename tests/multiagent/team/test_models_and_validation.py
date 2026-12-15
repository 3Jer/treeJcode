import pytest

from treejcode.config import AppConfig


def test_config(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TREEJCODE_API_KEY", "fake")
    for name, value in dict(
        ENABLED="false", MAX_TEAMMATES="3", MAX_WAKES="2", DEFAULT_MAX_TURNS="6"
    ).items():
        monkeypatch.setenv("TREEJCODE_TEAM_" + name, value)
    cfg = AppConfig.from_env().team
    assert not cfg.enabled and cfg.max_teammates == 3
    assert cfg.max_wakes_per_teammate == 2 and cfg.default_max_turns_per_wake == 6
    with pytest.raises(ValueError):
        type(cfg)(teams_dir_name="../escape")


def test_names():
    from treejcode.multiagent.team.models import TeamError, validate_member_name, validate_team_name

    assert validate_team_name(" a.b ") == "a.b"
    assert validate_member_name(" alice_2 ") == "alice_2"
    for bad in ("..", "a..b", "a.", "a.lock", "/a", "-a", "中", "a" * 25, ""):
        with pytest.raises(TeamError):
            validate_team_name(bad)
    for bad in ("lead", "teamlead", "all", "*", "a.b", "/a", "a" * 25, ""):
        with pytest.raises(TeamError):
            validate_member_name(bad)
