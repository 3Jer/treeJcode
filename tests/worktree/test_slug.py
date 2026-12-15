import pytest


def test_slug():
    from treejcode.worktree.slug import (
        WorktreeError,
        branch_name_for_slug,
        flatten_slug,
        generate_agent_slug,
        is_ephemeral_slug,
        validate_slug,
    )

    for name in ("team-refactor/alice", "my-feature", "v1.2_fix", "x" * 64):
        assert validate_slug(name) == name
    assert flatten_slug("team/alice") == "team+alice"
    assert branch_name_for_slug("team/alice") == "worktree-team+alice"
    for name in (
        "../etc/passwd",
        ".",
        "..",
        "a..b",
        "-flag",
        "a/b.lock",
        "a+b",
        "a//b",
        " a",
        "a ",
        "é",
        "a" * 65,
        "a.",
        "a\\b",
        "a\x00",
        "",
        "a/",
        "/a",
    ):
        with pytest.raises(WorktreeError):
            validate_slug(name)
    assert is_ephemeral_slug(generate_agent_slug()) and is_ephemeral_slug("wf_dead-beef")
    assert not any(map(is_ephemeral_slug, ["agent-aaaaa", "agent-manual", "wf_projects"]))
