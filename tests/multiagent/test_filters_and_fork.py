import pytest

from treejcode.config import SubAgentConfig
from treejcode.llm.anthropic import _serialize_message
from treejcode.llm.openai import _wire_messages
from treejcode.multiagent import AgentDefinition, SubAgentError
from treejcode.session.manager import ConversationManager
from treejcode.session.models import Message, ToolUseBlock
from treejcode.tools import BaseTool, ToolRegistry, setup_default_tools


def test_fork_messages():
    from treejcode.multiagent.fork import FORK_PLACEHOLDER_RESULT, build_forked_messages

    prefix = (
        Message.user_text("source"),
        Message(
            role="assistant",
            content=[ToolUseBlock(id="a", name="Agent"), ToolUseBlock(id="b", name="ReadFile")],
        ),
    )
    first, second = [build_forked_messages(prefix, task) for task in ("one", "two")]
    assert first[:-1] == prefix and first[0] is not prefix[0]
    assert first[-1].content[:2] == second[-1].content[:2]
    assert [b.tool_use_id for b in first[-1].content[:-1]] == ["a", "b"]
    assert all(b.content == FORK_PLACEHOLDER_RESULT for b in first[-1].content[:-1])
    assert "<fork_boilerplate>" in first[-1].text_content()
    assert first[-1].text_content().endswith("one")
    manager = ConversationManager()
    manager.replace_messages(first)
    assert manager.has_pending_user_turn
    assert [b["type"] for b in _serialize_message(first[-1])["content"]] == [
        "tool_result",
        "tool_result",
        "text",
    ]
    assert [x["role"] for x in _wire_messages(first[-1])] == ["tool", "tool", "user"]


def test_filters():
    from treejcode.multiagent.filters import filter_definition_tools

    registry = setup_default_tools(ToolRegistry())
    registry.disable("Grep")
    for name in ("Agent", "TaskOutput", "LoadSkill"):
        registry.register(BaseTool(name, "", {}, "read", registry.get("Glob").execute))

    def allowed(tools, mode="default", depth=1, read=False):
        definition = AgentDefinition(
            "test",
            "demo",
            "test",
            "user",
            tools=tools,
            disallowed_tools=("Edit*", "glob"),
            read_only=read,
        )
        return filter_definition_tools(
            registry, definition, effective_mode=mode, depth=depth, max_depth=3
        )

    assert allowed(("*",)) == {"ReadFile", "WriteFile", "Bash"}
    assert allowed(("*File", "Agent"), depth=2) == {"ReadFile", "WriteFile"}
    assert allowed(None, mode="plan") == allowed(("*",), read=True) == {"ReadFile"}
    assert allowed(("R*",)) == {"ReadFile"}


def test_guard_and_model():
    from treejcode.multiagent.filters import resolve_subagent_model, validate_agent_invocation

    cfg = SubAgentConfig(model_aliases={"MiNi": "x"}, max_depth=3)
    assert [
        resolve_subagent_model(m, config=cfg) for m in (" FAST ", "mini", "inherit", " custom ")
    ] == [None, "x", None, "custom"]
    for source, depth, history, params, error in [
        ("main", 0, (), {"isolation": "docker"}, "Unsupported isolation"),
        ("fork", 1, (), {}, "another forked"),
        ("main", 0, (Message.user_text("<FORK_BOILERPLATE>"),), {}, "another forked"),
        ("subagent", 1, (), {}, "Definition"),
        ("fork", 2, (), {"subagent_type": "Plan"}, "limit"),
        ("hook_agent", 0, (), {}, "limit"),
    ]:
        with pytest.raises(SubAgentError, match=error):
            validate_agent_invocation(
                params, query_source=source, depth=depth, parent_messages=history, config=cfg
            )
