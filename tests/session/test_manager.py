import pytest

from treejcode.llm.base import (
    MessageDoneEvent,
    TextDeltaEvent,
    ThinkingDeltaEvent,
    ThinkingSignatureEvent,
    UsageEvent,
)
from treejcode.session.models import Message, TextBlock, ThinkingBlock, TokenUsage


def test_conversation_enforces_role_alternation_and_counts_usage():
    from treejcode.session.manager import ConversationManager

    conversation = ConversationManager()
    with pytest.raises(ValueError, match="No pending user turn"):
        conversation.commit_assistant_turn([TextBlock(text="Unexpected")])

    assert conversation.begin_user_turn("First") == Message.user_text("First")
    with pytest.raises(ValueError, match="already pending"):
        conversation.begin_user_turn("Not yet")
    assert conversation.commit_assistant_turn(
        [TextBlock(text="One")], TokenUsage(input_tokens=3, output_tokens=4)
    ) == Message.assistant_text("One")
    conversation.begin_user_turn("Second")
    conversation.commit_assistant_turn(
        [TextBlock(text="Two")], TokenUsage(input_tokens=8, output_tokens=2)
    )

    assert conversation.messages == (
        Message.user_text("First"),
        Message.assistant_text("One"),
        Message.user_text("Second"),
        Message.assistant_text("Two"),
    )
    assert conversation.last_usage == TokenUsage(input_tokens=8, output_tokens=2)
    assert conversation.total_usage == TokenUsage(input_tokens=11, output_tokens=6)
    conversation.clear()
    assert conversation.messages == ()
    assert conversation.last_usage == conversation.total_usage == TokenUsage()


def test_history_and_usage_are_snapshots():
    from treejcode.session.manager import ConversationManager

    conversation = ConversationManager()
    user = conversation.begin_user_turn("Question")
    user.content.clear()
    blocks = [TextBlock(text="Answer")]
    usage = TokenUsage(input_tokens=3, output_tokens=2)
    answer = conversation.commit_assistant_turn(blocks, usage)
    blocks[0].text = "Changed block"
    answer.content.clear()
    usage.input_tokens = 99
    conversation.messages[0].content.clear()
    conversation.last_usage.output_tokens = 99
    conversation.total_usage.output_tokens = 99

    assert conversation.messages == (
        Message.user_text("Question"),
        Message.assistant_text("Answer"),
    )
    assert (
        conversation.last_usage
        == conversation.total_usage
        == TokenUsage(input_tokens=3, output_tokens=2)
    )


@pytest.mark.parametrize(
    "partial_blocks", [None, [], [TextBlock(text=""), ThinkingBlock(thinking="")]]
)
def test_abort_rolls_back_unanswered_turn_without_counting_usage(partial_blocks):
    from treejcode.session.manager import ConversationManager

    conversation = ConversationManager()
    conversation.begin_user_turn("Completed")
    conversation.commit_assistant_turn([TextBlock(text="Answer")], TokenUsage(input_tokens=3))
    conversation.begin_user_turn("Cancelled")
    conversation.abort_pending_turn(partial_blocks, TokenUsage(input_tokens=7))

    assert conversation.messages == (
        Message.user_text("Completed"),
        Message.assistant_text("Answer"),
    )
    assert conversation.last_usage == conversation.total_usage == TokenUsage(input_tokens=3)
    assert conversation.begin_user_turn("New question") == Message.user_text("New question")


@pytest.mark.parametrize("block", [TextBlock(text="Partial"), ThinkingBlock(thinking="Partial")])
def test_abort_preserves_partial_reply_and_usage(block):
    from treejcode.session.manager import ConversationManager

    conversation = ConversationManager()
    conversation.begin_user_turn("Question")
    conversation.abort_pending_turn([block], TokenUsage(input_tokens=3, output_tokens=1))
    conversation.abort_pending_turn()

    assert conversation.messages == (
        Message.user_text("Question"),
        Message(role="assistant", content=[block]),
    )
    assert (
        conversation.last_usage
        == conversation.total_usage
        == TokenUsage(input_tokens=3, output_tokens=1)
    )
    conversation.begin_user_turn("Next")
    conversation.commit_assistant_turn([TextBlock(text="Done")])
    assert conversation.last_usage == TokenUsage()
    assert conversation.total_usage.total_tokens == 4


def test_accumulator_orders_blocks_and_only_explicit_commit_finalizes_turn():
    from treejcode.session.manager import ConversationManager, StreamTurnAccumulator

    conversation = ConversationManager()
    accumulator = StreamTurnAccumulator()
    conversation.begin_user_turn("Question")
    for event in (
        UsageEvent(usage=TokenUsage(input_tokens=5)),
        TextDeltaEvent(delta="An", block_index=2),
        ThinkingDeltaEvent(delta="Plan ", block_index=0),
        ThinkingDeltaEvent(delta="first", block_index=0),
        ThinkingSignatureEvent(signature="sig", block_index=0),
        ThinkingSignatureEvent(signature="nature", block_index=0),
        TextDeltaEvent(delta="swer", block_index=2),
        UsageEvent(usage=TokenUsage(input_tokens=5, output_tokens=7)),
    ):
        accumulator.consume(event)

    assert conversation.messages == (Message.user_text("Question"),)
    assert accumulator.stop_reason is None
    assert accumulator.blocks == [
        ThinkingBlock(thinking="Plan first", signature="signature"),
        TextBlock(text="Answer"),
    ]
    assert accumulator.usage == TokenUsage(input_tokens=5, output_tokens=7)
    accumulator.blocks[0].thinking = "Changed"
    accumulator.usage.input_tokens = 999

    accumulator.consume(MessageDoneEvent(stop_reason="end_turn"))
    assert accumulator.stop_reason == "end_turn"
    answer = conversation.commit_assistant_turn(accumulator.blocks, accumulator.usage)
    assert answer.thinking_content() == "Plan first"
    assert answer.text_content() == "Answer"
    assert conversation.total_usage.total_tokens == 12


def test_replace_atomic_and_usage():
    from treejcode.session.manager import ConversationManager
    from treejcode.session.models import ToolResultBlock, ToolUseBlock

    c = ConversationManager()
    u = c.begin_user_turn("request")
    usage = TokenUsage(input_tokens=7, cache_read_input_tokens=4, cache_creation_input_tokens=2)
    a = c.commit_assistant_turn([ToolUseBlock(name="tool", id="id")], usage)
    r = c.add_tool_results([ToolResultBlock(tool_use_id="id", content="ok")])
    c.record_usage(usage)
    assert c.total_usage.context_tokens == 14 and c.last_usage == usage
    for invalid in (
        [],
        [r],
        [a],
        [u, u],
        [u, a],
        [u, a, u],
        [u, Message.assistant_text("x"), r],
        [u, a, Message.tool_results(r.content * 2)],
    ):
        with pytest.raises(ValueError):
            c.replace_messages(invalid)
        assert c.messages == (u, a, r)
    assert c.replace_messages([u, a, r]) == (u, a, r)
    u.content.clear()
    assert c.messages[0].text_content() == "request"
    assert c.last_usage == TokenUsage()
    assert (
        c.total_usage.cache_read_input_tokens == 8
        and c.total_usage.cache_creation_input_tokens == 4
    )
