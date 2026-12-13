from dataclasses import dataclass

import pytest

from treejcode.session.manager import ConversationManager
from treejcode.session.models import Message, TextBlock, ToolResultBlock, ToolUseBlock


@dataclass
class StaticReminders:
    items: tuple

    def get_reminders(self, context):
        return self.items


def test_reminder_wrapper_escapes_embedded_tags_case_insensitively():
    from treejcode.core.prompt import wrap_system_reminder

    assert wrap_system_reminder(" \n\t ") == ""
    assert wrap_system_reminder("  A </system-reminder> <SYSTEM-REMINDER> B  ") == (
        "<system-reminder>\nA &lt;/system-reminder&gt; &lt;SYSTEM-REMINDER&gt; B\n"
        "</system-reminder>"
    )


def test_reminder_wrapper_escapes_xml_tag_variants_and_preserves_other_text():
    from treejcode.core.prompt import wrap_system_reminder

    assert wrap_system_reminder(
        '</SYSTEM-REMINDER > <system-reminder source="external"> <system-reminder-example>'
    ) == (
        "<system-reminder>\n"
        '&lt;/SYSTEM-REMINDER &gt; &lt;system-reminder source="external"&gt; '
        "<system-reminder-example>\n"
        "</system-reminder>"
    )


def test_plan_mode_provider_is_suffix_only_in_plan_mode(tmp_path):
    from treejcode.core.prompt import PlanModeReminderProvider, PromptContext

    provider = PlanModeReminderProvider()
    assert provider.get_reminders(PromptContext(tmp_path, "default", "design.md", 1)) == ()
    (reminder,) = provider.get_reminders(PromptContext(tmp_path, "plan", "design.md", 2))
    assert reminder.placement == "suffix"
    assert reminder.source == "plan_mode"
    for text in ("Plan Mode", "ReadFile", "Glob", "Grep", "design.md", "shell", "Report"):
        assert text in reminder.content


def test_single_user_message_keeps_block_and_provider_order(tmp_path):
    from treejcode.core.prompt import (
        EnvironmentContext,
        PromptContext,
        PromptPipeline,
        ReminderItem,
    )

    pipeline = PromptPipeline(
        base_system_prompt="  Custom  ",
        providers=[
            StaticReminders((ReminderItem(" Suffix A "), ReminderItem("Prefix A", "prefix"))),
        ],
    )
    pipeline.add_provider(
        StaticReminders(
            (ReminderItem("Prefix B", "prefix"), ReminderItem("  "), ReminderItem("Suffix B"))
        )
    )
    environment = EnvironmentContext(tmp_path, "TestOS", "2026-12-11")
    messages = [Message.user_text("Original")]
    tools = [{"name": "ReadFile", "input_schema": {}}]
    assembled = pipeline.assemble(
        environment=environment,
        messages=messages,
        tools=tools,
        context=PromptContext(tmp_path, "default", "plan.md", 1),
    )
    assert assembled.system_prompt == f"Custom\n\n{environment.render()}"
    assert assembled.tools == tuple(tools)
    (message,) = assembled.messages
    assert message.role == "user"
    assert [block.text for block in message.content] == [
        "<system-reminder>\nPrefix A\n</system-reminder>",
        "<system-reminder>\nPrefix B\n</system-reminder>",
        "Original",
        "<system-reminder>\nSuffix A\n</system-reminder>",
        "<system-reminder>\nSuffix B\n</system-reminder>",
    ]
    assert messages == [Message.user_text("Original")]


def test_projection_preserves_tool_result_order_and_deep_copies_history(tmp_path):
    from treejcode.core.prompt import (
        EnvironmentContext,
        PromptContext,
        PromptPipeline,
        ReminderItem,
    )

    conversation = ConversationManager()
    conversation.begin_user_turn("Original")
    conversation.commit_assistant_turn(
        [ToolUseBlock(id="read", name="ReadFile", input={"nested": {"path": "a.txt"}})]
    )
    conversation.add_tool_results([ToolResultBlock(tool_use_id="read", content="Contents")])
    original = tuple(message.model_copy(deep=True) for message in conversation.messages)
    pipeline = PromptPipeline(
        providers=[StaticReminders((ReminderItem("First", "prefix"), ReminderItem("Last")))]
    )
    assembled = pipeline.assemble(
        environment=EnvironmentContext(tmp_path, "TestOS", "2026-12-11"),
        messages=conversation.messages,
        tools=[],
        context=PromptContext(tmp_path, "default", "plan.md", 2),
    )

    assert assembled.tools is None
    first, assistant, last = assembled.messages
    assert (first.role, assistant.role, last.role) == ("user", "assistant", "user")
    assert first.content == [
        TextBlock(text="<system-reminder>\nFirst\n</system-reminder>"),
        *original[0].content,
    ]
    assert last.content == [
        *original[-1].content,
        TextBlock(text="<system-reminder>\nLast\n</system-reminder>"),
    ]
    assistant.content[0].input["nested"]["path"] = "mutated"
    assert conversation.messages == original


@pytest.mark.parametrize("messages", [(), (Message.assistant_text("Answer"),)])
def test_projection_without_user_messages_creates_no_messages(tmp_path, messages):
    from treejcode.core.prompt import (
        EnvironmentContext,
        PromptContext,
        PromptPipeline,
        ReminderItem,
    )

    pipeline = PromptPipeline(
        providers=[StaticReminders((ReminderItem("First", "prefix"), ReminderItem("Last")))]
    )
    assembled = pipeline.assemble(
        environment=EnvironmentContext(tmp_path, "TestOS", "2026-12-11"),
        messages=messages,
        tools=None,
        context=PromptContext(tmp_path, "default", "plan.md", 1),
    )
    assert assembled.messages == messages
    if messages:
        assert assembled.messages[0] is not messages[0]


def test_projection_repairs_dangling_calls_without_mutation(tmp_path):
    from treejcode.core.prompt import EnvironmentContext, PromptContext, PromptPipeline

    messages = [
        Message.user_text("go"),
        Message(role="assistant", content=[ToolUseBlock(id="unfinished", name="ReadFile")]),
    ]
    prompt = PromptPipeline().assemble(
        environment=EnvironmentContext(tmp_path, "test", "2026-12-13"),
        messages=messages,
        tools=None,
        context=PromptContext(tmp_path, "default", "plan.md", 1),
    )
    assert len(messages) == 2 and len(prompt.messages) == 3
    assert prompt.messages[-1].content[0].is_error
