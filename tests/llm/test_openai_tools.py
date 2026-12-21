import json

import pytest

from treejcode.llm.base import ErrorEvent, MessageDoneEvent, TextDeltaEvent, ToolUseEvent
from treejcode.session.models import Message, TextBlock, ToolResultBlock, ToolUseBlock


def _choice(*calls, finish_reason=None, **delta):
    if calls:
        delta["tool_calls"] = calls
    return {"choices": [{"delta": delta, "finish_reason": finish_reason}]}


async def test_openai_serializes_tool_schemas_and_history(tool_chat, tool_schema):
    messages = [
        Message(
            role="assistant",
            content=[
                ToolUseBlock(id="a", name="ReadFile", input={"path": "x", "limit": 2}),
                ToolUseBlock(id="b", name="Glob"),
            ],
        ),
        Message(
            role="user",
            content=[
                TextBlock(text=""),
                ToolResultBlock(tool_use_id="a", content="text"),
                ToolResultBlock(tool_use_id="b", content="failed", is_error=True),
            ],
        ),
        Message(
            role="assistant",
            content=[TextBlock(text="searching"), ToolUseBlock(id="c", name="Glob")],
        ),
        Message.tool_results([ToolResultBlock(tool_use_id="c", content="x")]),
    ]
    payload, _ = await tool_chat(
        "openai",
        ["[DONE]"],
        system_prompt="system",
        messages=messages,
        tools=[tool_schema],
    )
    assert payload["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "ReadFile",
                "description": "Read a file",
                "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
            },
        }
    ]
    assert payload["messages"] == [
        {"role": "system", "content": "system"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "a",
                    "type": "function",
                    "function": {"name": "ReadFile", "arguments": '{"path":"x","limit":2}'},
                },
                {"id": "b", "type": "function", "function": {"name": "Glob", "arguments": "{}"}},
            ],
        },
        {"role": "tool", "tool_call_id": "a", "content": "text"},
        {"role": "tool", "tool_call_id": "b", "content": "failed"},
        {"role": "user", "content": ""},
        {
            "role": "assistant",
            "content": "searching",
            "tool_calls": [
                {"id": "c", "type": "function", "function": {"name": "Glob", "arguments": "{}"}},
            ],
        },
        {"role": "tool", "tool_call_id": "c", "content": "x"},
    ]


async def test_openai_separates_reminder_text_blocks_after_tool_results(tool_chat):
    prefix = "<system-reminder>\nPrefix\n</system-reminder>"
    suffix = "<system-reminder>\nSuffix\n</system-reminder>"
    user = Message(
        role="user",
        content=[TextBlock(text=prefix), TextBlock(text="Fix the bug"), TextBlock(text=suffix)],
    )
    call = Message(role="assistant", content=[ToolUseBlock(id="read", name="ReadFile")])
    result = Message(
        role="user",
        content=[ToolResultBlock(tool_use_id="read", content="Contents"), TextBlock(text=suffix)],
    )
    payload, _ = await tool_chat("openai", ["[DONE]"], messages=[user, call, result])
    first, assistant, tool, last = payload["messages"]
    assert first == {"role": "user", "content": f"{prefix}\n\nFix the bug\n\n{suffix}"}
    assert assistant["tool_calls"][0]["id"] == "read"
    assert tool == {"role": "tool", "tool_call_id": "read", "content": "Contents"}
    assert last == {"role": "user", "content": suffix}
    assert user.text_content() == f"{prefix}Fix the bug{suffix}"


@pytest.mark.parametrize("tools", [None, []])
async def test_openai_omits_empty_schemas(tool_chat, tools):
    payload, _ = await tool_chat("openai", ["[DONE]"], tools=tools)
    assert "tools" not in payload


@pytest.mark.parametrize("ending", ["finish", "done", "eof"])
async def test_openai_flushes_interleaved_tool_calls_once_in_index_order(tool_chat, ending):
    frames = [
        _choice(
            {"index": 1, "id": "b", "function": {"name": "Glob"}},
            {"index": 0, "id": "a", "function": {"name": "ReadFile", "arguments": '{"pa'}},
            content="Reading",
        ),
        _choice(
            {"index": 0, "function": {"arguments": 'th":"x"}'}},
            {"index": 1, "function": {"arguments": ""}},
        ),
    ]
    if ending == "finish":
        frames.append(_choice(finish_reason="tool_calls"))
    if ending != "eof":
        frames.append("[DONE]")
    _, events = await tool_chat("openai", frames)
    assert events == [
        TextDeltaEvent(delta="Reading", block_index=1),
        ToolUseEvent(id="a", name="ReadFile", input={"path": "x"}, block_index=2),
        ToolUseEvent(id="b", name="Glob", input={}, block_index=3),
        MessageDoneEvent(stop_reason="tool_calls" if ending == "finish" else None),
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
async def test_openai_recovers_invalid_tool_arguments(tool_chat, argument):
    _, events = await tool_chat(
        "openai",
        [
            _choice(
                {"index": 0, "id": "a", "function": {"name": "ReadFile", "arguments": argument}}
            ),
            _choice(finish_reason="tool_calls"),
            "[DONE]",
        ],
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
    payload, _ = await tool_chat("openai", ["[DONE]"], messages=[history])
    arguments = payload["messages"][0]["tool_calls"][0]["function"]["arguments"]
    assert json.loads(arguments) == call.input


async def test_openai_blank_arguments_are_empty(tool_chat):
    call = {"index": 0, "id": "a", "function": {"name": "Glob", "arguments": " "}}
    _, events = await tool_chat("openai", [_choice(call), "[DONE]"])
    assert events[0] == ToolUseEvent(id="a", name="Glob", input={}, block_index=2)


@pytest.mark.parametrize("frame", ["{broken", "[]"])
async def test_openai_rejects_invalid_sse_frame(tool_chat, frame):
    _, events = await tool_chat("openai", [frame])
    assert len(events) == 1
    assert isinstance(events[0], ErrorEvent)
