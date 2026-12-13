from contextlib import aclosing

from treejcode.llm.base import ErrorEvent, MessageDoneEvent, TextDeltaEvent
from treejcode.session.models import Message


async def test_fake_returns_scripted_turns_and_captures_history():
    from treejcode.llm.fake import FakeLLMClient

    client = FakeLLMClient(
        [[TextDeltaEvent(delta="Answer"), MessageDoneEvent()], [MessageDoneEvent()]]
    )
    messages = [Message.user_text("Question")]
    first = [
        event async for event in client.stream_chat(system_prompt="Test system", messages=messages)
    ]

    messages.extend([Message.assistant_text("Answer"), Message.user_text("Follow-up")])
    second = [event async for event in client.stream_chat(system_prompt=None, messages=messages)]
    messages[0].content.clear()

    assert first == [TextDeltaEvent(delta="Answer"), MessageDoneEvent()]
    assert second == [MessageDoneEvent()]
    assert client.requests[0].system_prompt == "Test system"
    assert client.requests[0].messages == (Message.user_text("Question"),)
    assert [item.text_content() for item in client.requests[1].messages] == [
        "Question",
        "Answer",
        "Follow-up",
    ]
    await client.aclose()
    assert client.closed


async def test_fake_closes_script_when_consumer_stops_early():
    from treejcode.llm.fake import FakeLLMClient

    closed = False

    async def script():
        nonlocal closed
        try:
            yield TextDeltaEvent(delta="Partial")
            yield MessageDoneEvent()
        finally:
            closed = True

    client = FakeLLMClient([script()])
    async with aclosing(client.stream_chat(system_prompt=None, messages=[])) as events:
        assert await anext(events) == TextDeltaEvent(delta="Partial")

    assert closed
    assert [event async for event in client.stream_chat(system_prompt=None, messages=[])] == [
        ErrorEvent(message="No scripted response is available.")
    ]


async def test_model_override():
    from treejcode.llm.fake import FakeLLMClient

    client = FakeLLMClient([[], []])
    for model in ("fork", None):
        async for _ in client.stream_chat(system_prompt=None, messages=[], model=model):
            pass
    assert [r.model for r in client.requests] == ["fork", None]
