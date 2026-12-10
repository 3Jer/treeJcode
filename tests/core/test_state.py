import pytest

from treejcode.session.models import TextBlock, ToolUseBlock


@pytest.mark.parametrize("reason", [None, "stop", "tool_use", "tool_calls", "length"])
def test_turn_classification_depends_only_on_tool_blocks(reason):
    from treejcode.core.state import TurnDecision, classify_turn

    text = TextBlock(text="reply")
    call = ToolUseBlock(id="1", name="ReadFile")
    assert classify_turn([text, call], reason) is TurnDecision.CONTINUE
    assert classify_turn([text], reason) is TurnDecision.TERMINAL


@pytest.mark.parametrize(
    ("reason", "expected"), [("max_tokens", True), ("length", True), ("stop", False), (None, False)]
)
def test_max_tokens_stop(reason, expected):
    from treejcode.core.state import is_max_tokens_stop

    assert is_max_tokens_stop(reason) is expected
