import pytest

from treejcode.llm import base
from treejcode.session import models
from treejcode.session.manager import ConversationManager, StreamTurnAccumulator


def _tool_use(call_id="a"):
    return models.ToolUseBlock(id=call_id, name="ReadFile", input={"path": "a.txt"})


def _result(call_id):
    return models.ToolResultBlock(tool_use_id=call_id, content="result", is_error=True)


def test_tool_blocks_round_trip():
    assistant = models.Message(role="assistant", content=[_tool_use()])
    user = models.Message.tool_results([_result("a")])
    assert assistant.tool_uses() == [_tool_use()]
    assert user.role == "user"
    for message in (assistant, user):
        assert models.Message.model_validate(message.model_dump()) == message
    with pytest.raises(ValueError):
        models.Message.tool_results([])


@pytest.mark.parametrize("ids", [[], ["a"], ["a", "x"], ["a", "a"], ["a", "b", "b"]])
def test_rejects_tool_results_without_exact_pairing(ids):
    manager = ConversationManager()
    manager.begin_user_turn("read")
    manager.commit_assistant_turn([_tool_use(), _tool_use("b")])
    before = manager.messages
    with pytest.raises(ValueError):
        manager.add_tool_results([_result(item) for item in ids])
    assert manager.messages == before


@pytest.mark.parametrize("latest", ["empty", "user", "assistant"])
def test_tool_results_require_preceding_assistant_calls(latest):
    manager = ConversationManager()
    if latest != "empty":
        manager.begin_user_turn("start")
    if latest == "assistant":
        manager.commit_assistant_turn([models.TextBlock(text="done")])
    with pytest.raises(ValueError):
        manager.add_tool_results([_result("a")])


def test_tool_results_are_one_pending_user_message_and_copied():
    manager = ConversationManager()
    manager.begin_user_turn("read")
    manager.commit_assistant_turn([_tool_use(), _tool_use("b")])
    results = [_result("b"), _result("a")]
    committed = manager.add_tool_results(results)
    assert manager.messages[-1] == models.Message.tool_results(results)
    committed.content[0].content = "changed"
    results[1].content = "also changed"
    assert manager.messages[-1].content == [_result("b"), _result("a")]
    manager.commit_assistant_turn([models.TextBlock(text="done")])


def test_unresolved_tool_calls_require_a_tool_result_turn():
    manager = ConversationManager()
    manager.begin_user_turn("read")
    manager.commit_assistant_turn([_tool_use()])
    with pytest.raises(ValueError):
        manager.begin_user_turn("next")
    manager.add_tool_results([_result("a")])


def test_stream_accumulator_orders_and_isolates_tool_inputs():
    accumulator = StreamTurnAccumulator()
    event = base.ToolUseEvent(id="b", name="Glob", input={"paths": ["b"]}, block_index=3)
    accumulator.consume(event)
    accumulator.consume(base.TextDeltaEvent(delta="answer", block_index=1))
    accumulator.consume(base.ThinkingDeltaEvent(delta="plan", block_index=0))
    accumulator.consume(base.ToolUseEvent(id="a", name="ReadFile", block_index=2))
    event.input["paths"].append("changed")
    accumulator.blocks[3].input["paths"].append("changed again")
    assert accumulator.blocks == [
        models.ThinkingBlock(thinking="plan"),
        models.TextBlock(text="answer"),
        models.ToolUseBlock(id="a", name="ReadFile"),
        models.ToolUseBlock(id="b", name="Glob", input={"paths": ["b"]}),
    ]


def test_abort_preserves_partial_tool_use():
    manager = ConversationManager()
    manager.begin_user_turn("read")
    manager.abort_pending_turn([_tool_use()])
    assert manager.messages[-1].tool_uses() == [_tool_use()]
