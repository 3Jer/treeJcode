from treejcode.session.models import Message, TokenUsage


def test_windows():
    from treejcode.config import CompactionConfig
    from treejcode.core.compaction.tokens import compute_thresholds

    for window, auto, force, keep in [
        (200000, 167000, 177000, 20000),
        (1000000, 967000, 977000, 20000),
        (32000, 20400, 22800, 3600),
    ]:
        t = compute_thresholds(window, CompactionConfig())
        assert (t.auto_compact_threshold, t.force_compact_threshold, t.keep_recent_tokens) == (
            auto,
            force,
            keep,
        )


def test_watermark():
    from treejcode.core.compaction.tokens import ContextTokenTracker

    tracker = ContextTokenTracker()
    messages = [Message.user_text("abc"), Message.assistant_text("中文文")]
    tracker.record_api_usage(TokenUsage(input_tokens=170000), 1)
    assert tracker.estimate_current_tokens(messages) == 170006
    tracker.reset_after_compaction(messages)
    assert tracker.estimate_current_tokens(messages) == 11
