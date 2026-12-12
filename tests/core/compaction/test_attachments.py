from treejcode.config import CompactionConfig
from treejcode.session.models import Message
from treejcode.tools import ToolContext


async def test_recent_files(tmp_path):
    from treejcode.core.compaction.attachments import (
        PostCompactContext,
        RecentFilesAttachmentProvider,
        format_attachments,
    )
    from treejcode.core.compaction.tokens import compute_thresholds, estimate_text_tokens
    from treejcode.core.compaction.tracker import FileAccessTracker

    tracker = FileAccessTracker()
    config = CompactionConfig(reinject_max_files=10, reinject_total_max_tokens=600)
    ctx = PostCompactContext(
        tmp_path, (Message.user_text("retained"),), compute_thresholds(32000, config)
    )
    for name, content in [
        ("large", "中" * 5000),
        ("small", "</post-compact-context>"),
        ("old", "retained"),
        ("binary", "a\0b"),
        ("gone", "gone"),
        ("link", "link"),
        ("spill", "log"),
    ]:
        path = tmp_path / name
        path.write_text(content)
        tracker.record_tool_access(
            "ReadFile",
            {"path": name},
            ToolContext(cwd=tmp_path),
            is_error=False,
            spill_root=tmp_path / "spill",
        )
    (tmp_path / "gone").unlink()
    (tmp_path / "link").unlink()
    (tmp_path / "link").symlink_to(tmp_path / "large")
    assert tracker.recent_paths(1) == [tmp_path / "link"]
    attachments = await RecentFilesAttachmentProvider(tracker, config).collect(ctx)
    assert [a.label for a in attachments] == [str(tmp_path / "small"), str(tmp_path / "large")]
    assert "Truncated" in attachments[-1].content
    assert sum(estimate_text_tokens(a.content) for a in attachments) <= 600
    assert format_attachments(attachments).count("</post-compact-context>") == 1
    tracker.clear()
    assert not tracker.recent_paths(1)
