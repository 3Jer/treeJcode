from treejcode.config import CompactionConfig, SkillConfig
from treejcode.core.compaction import PostCompactContext, compute_thresholds
from treejcode.core.compaction.tokens import estimate_text_tokens
from treejcode.session.models import Message, ToolResultBlock


async def test_attachments(tmp_path, manager, skill_file):
    from treejcode.skills.tracker import ActivatedSkillTracker, SkillAttachmentProvider

    tracker = ActivatedSkillTracker()
    for name in ("one", "two", "one", "seen", "forked", "deleted"):
        tracker.record(name)
        if name != "deleted":
            skill_file(name, body="界" * 1000, options="mode: fork" if name == "forked" else "")
    assert tracker.recent_names() == ("deleted", "forked", "seen", "one", "two")
    msg = Message.tool_results([ToolResultBlock(tool_use_id="id", content='<skill name="seen">')])
    ctx = PostCompactContext(tmp_path, (msg,), compute_thresholds(100000, CompactionConfig()))
    config = SkillConfig(reinject_skill_max_tokens=256, reinject_total_max_tokens=512)
    provider = SkillAttachmentProvider(manager, tracker, config)
    (attachment,) = await provider.collect(ctx)
    assert attachment.source == "skills" and attachment.label == "Skill: one"
    assert estimate_text_tokens(attachment.content) <= 256
    assert attachment.content.endswith("[Truncated for post-compact skill budget]")
    tracker.clear()
    assert not await provider.collect(ctx)
