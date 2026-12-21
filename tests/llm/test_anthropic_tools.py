import pytest

from treejcode.llm.base import ErrorEvent, MessageDoneEvent, ToolUseEvent
from treejcode.session.models import Message, TextBlock, ToolResultBlock, ToolUseBlock


def _start(index, **fields):
    return {
        "type": "content_block_start",
        "index": index,
        "content_block": {"type": "tool_use", "id": f"call-{index}", "name": "ReadFile", **fields},
    }


def _fragment(index, text):
    return {
        "type": "content_block_delta",
        "index": index,
        "delta": {"type": "input_json_delta", "partial_json": text},
    }


def _stop(index):
    return {"type": "content_block_stop", "index": index}


async def test_anthropic_tool_schemas_and_history(tool_chat, tool_schema):
    call = ToolUseBlock(id="call-1", name="ReadFile", input={"path": "x"})
    result = ToolResultBlock(tool_use_id="call-1", content="failed", is_error=True)
    payload, _ = await tool_chat(
        "anthropic",
        [{"type": "message_stop"}],
        tools=[tool_schema],
        messages=[Message(role="assistant", content=[call]), Message.tool_results([result])],
    )
    assert payload["tools"] == [{**tool_schema, "cache_control": {"type": "ephemeral"}}]
    assert payload["messages"] == [
        {
            "role": "assistant",
            "content": [
                {"type": "tool_use", "id": "call-1", "name": "ReadFile", "input": {"path": "x"}}
            ],
        },
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "cache_control": {"type": "ephemeral"},
                    "tool_use_id": "call-1",
                    "content": "failed",
                    "is_error": True,
                }
            ],
        },
    ]


async def test_anthropic_keeps_reminders_in_discrete_blocks(tool_chat):
    prefix = "<system-reminder>\nPrefix\n</system-reminder>"
    suffix = "<system-reminder>\nSuffix\n</system-reminder>"
    call = Message(role="assistant", content=[ToolUseBlock(id="read", name="ReadFile")])
    payload, _ = await tool_chat(
        "anthropic",
        [{"type": "message_stop"}],
        system_prompt="Static instructions",
        messages=[
            Message(
                role="user",
                content=[TextBlock(text=text) for text in (prefix, "Fix the bug", suffix)],
            ),
            call,
            Message(
                role="user",
                content=[
                    ToolResultBlock(tool_use_id="read", content="Contents"),
                    TextBlock(text=suffix),
                ],
            ),
        ],
    )
    assert payload["system"] == [
        {"type": "text", "text": "Static instructions", "cache_control": {"type": "ephemeral"}}
    ]
    first, assistant, last = payload["messages"]
    assert first == {
        "role": "user",
        "content": [
            {"type": "text", "text": prefix},
            {"type": "text", "text": "Fix the bug"},
            {"type": "text", "text": suffix},
        ],
    }
    assert assistant["content"][0]["id"] == "read"
    assert last == {
        "role": "user",
        "content": [
            {
                "type": "tool_result",
                "tool_use_id": "read",
                "content": "Contents",
                "is_error": False,
            },
            {"type": "text", "text": suffix, "cache_control": {"type": "ephemeral"}},
        ],
    }


@pytest.mark.parametrize("tools", [None, []])
async def test_anthropic_omits_empty_schemas(tool_chat, tools):
    payload, _ = await tool_chat("anthropic", [{"type": "message_stop"}], tools=tools)
    assert "tools" not in payload


async def test_anthropic_accumulates_fragments_and_preserves_initial_input(tool_chat):
    _, events = await tool_chat(
        "anthropic",
        [
            _start(1, input={}),
            _fragment(1, '{"pa'),
            _start(2),
            _fragment(1, 'th":"x"}'),
            _stop(1),
            _stop(2),
            _start(3, input={"path": "initial"}),
            _fragment(3, " "),
            _stop(3),
            {"type": "message_delta", "delta": {"stop_reason": "tool_use"}},
            {"type": "message_stop"},
        ],
    )
    assert events == [
        ToolUseEvent(id="call-1", name="ReadFile", input={"path": "x"}, block_index=1),
        ToolUseEvent(id="call-2", name="ReadFile", input={}, block_index=2),
        ToolUseEvent(id="call-3", name="ReadFile", input={"path": "initial"}, block_index=3),
        MessageDoneEvent(stop_reason="tool_use"),
    ]


@pytest.mark.parametrize(
    "argument",
    [
        '{"path":',
        "{broken",
        "[]",
        "null",
        '["a", "b"]',
        '"str"',
        "123",
        '{"x":NaN}',
        '{"x":Infinity}',
        '{"x":1e999}',
    ],
)
async def test_anthropic_recovers_invalid_tool_input(tool_chat, argument):
    _, events = await tool_chat(
        "anthropic", [_start(0), _fragment(0, argument), _stop(0), {"type": "message_stop"}]
    )
    assert isinstance(events[0], ToolUseEvent)
    call, done = events
    detail = {
        '{"path":': " (Expecting value)",
        "{broken": " (Expecting property name enclosed in double quotes)",
    }.get(argument, "")
    assert call.input == {
        "_raw": argument,
        "_parse_error": f"Tool arguments must be a valid JSON object{detail}.",
    }
    assert isinstance(done, MessageDoneEvent)

    history = Message(
        role="assistant", content=[ToolUseBlock(id=call.id, name=call.name, input=call.input)]
    )
    payload, _ = await tool_chat("anthropic", [{"type": "message_stop"}], messages=[history])
    assert payload["messages"][0]["content"][0]["input"] == call.input


@pytest.mark.parametrize("frame", ["{broken", "[]"])
async def test_anthropic_rejects_invalid_sse_frame(tool_chat, frame):
    _, events = await tool_chat("anthropic", [frame])
    assert len(events) == 1
    assert isinstance(events[0], ErrorEvent)


async def test_anthropic_message_stop_rejects_an_unfinished_tool_block(tool_chat):
    _, events = await tool_chat(
        "anthropic",
        [
            _start(0),
            _fragment(0, '{"path":'),
            {"type": "message_stop"},
        ],
    )
    assert len(events) == 1
    assert isinstance(events[0], ErrorEvent)


async def test_anthropic_recovers_non_object_initial_input_without_fragments(tool_chat):
    _, events = await tool_chat(
        "anthropic", [_start(0, input=["a"]), _stop(0), {"type": "message_stop"}]
    )
    assert isinstance(events[0], ToolUseEvent)
    assert events[0].input == {
        "_raw": '["a"]',
        "_parse_error": "Tool arguments must be a valid JSON object.",
    }
    assert isinstance(events[1], MessageDoneEvent)
