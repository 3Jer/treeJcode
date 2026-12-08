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


@pytest.mark.parametrize("argument", ["{broken", "[]", "null"])
async def test_openai_rejects_invalid_tool_arguments(tool_chat, argument):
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
    assert len(events) == 1
    assert isinstance(events[0], ErrorEvent)
