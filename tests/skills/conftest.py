import pytest

from treejcode.config import SecurityConfig


@pytest.fixture
def skill_file(tmp_path):
    def write(name, *, root=None, file=None, options="", body="private SOP", description="demo"):
        path = (root or tmp_path / ".treejcode/skills") / (file or f"{name}.md")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"---\nname: {name}\ndescription: {description}\n{options}\n---\n{body}",
            encoding="utf8",
        )
        return path

    return write


@pytest.fixture
def security(tmp_path):
    return SecurityConfig(global_config_dir=tmp_path / "user", sandbox_mode="off")


@pytest.fixture
def manager(tmp_path, security):
    from treejcode.skills.manager import SkillManager

    return SkillManager(tmp_path, security, builtin_dir=tmp_path / "builtin")
