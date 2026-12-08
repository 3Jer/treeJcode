from treejcode.llm.fake import FakeLLMClient


async def test_fake_records_a_snapshot_of_supplied_tools():
    client = FakeLLMClient([[], []])
    schema = {"name": "ReadFile", "description": "Read text", "input_schema": {"type": "object"}}
    assert [
        event async for event in client.stream_chat(system_prompt=None, messages=(), tools=[schema])
    ] == []
    schema["input_schema"]["type"] = "changed"
    assert client.requests[0].tools == (
        {"name": "ReadFile", "description": "Read text", "input_schema": {"type": "object"}},
    )
    assert [event async for event in client.stream_chat(system_prompt=None, messages=())] == []
    assert client.requests[1].tools is None
