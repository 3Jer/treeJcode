def test_block_discriminator_and_content_helpers():
    from treejcode.session.models import Message, TextBlock, ThinkingBlock

    message = Message.model_validate(
        {
            "role": "assistant",
            "content": [
                {"type": "thinking", "thinking": "A", "signature": "signed"},
                {"type": "text", "text": "First "},
                {"type": "thinking", "thinking": "B"},
                {"type": "text", "text": "answer"},
            ],
        }
    )

    assert isinstance(message.content[0], ThinkingBlock)
    assert message.content[0].signature == "signed"
    assert isinstance(message.content[1], TextBlock)
    assert message.text_content() == "First answer"
    assert message.thinking_content() == "AB"


def test_text_constructors_use_blocks_and_token_usage_adds_components():
    from treejcode.session.models import Message, TextBlock, TokenUsage

    assert Message.user_text("question").role == "user"
    assert Message.user_text("question").content == [TextBlock(text="question")]
    assert Message.assistant_text("answer").role == "assistant"
    assert Message.assistant_text("answer").content == [TextBlock(text="answer")]
    assert TokenUsage().total_tokens == 0
    assert TokenUsage(input_tokens=8, output_tokens=3).total_tokens == 11
