"""Project conversation history into a provider-independent prompt."""

from collections.abc import Sequence
from copy import copy
from dataclasses import dataclass
from typing import Any

from treejcode.core.prompt.environment import EnvironmentContext
from treejcode.core.prompt.reminders import PromptContext, ReminderProvider, wrap_system_reminder
from treejcode.core.prompt.sections import PromptSection, SystemPromptBuilder
from treejcode.session.models import Message, TextBlock
from treejcode.session.recovery import repair_message_chain


@dataclass(frozen=True)
class AssembledPrompt:
    system_prompt: str
    messages: tuple[Message, ...]
    tools: tuple[dict[str, Any], ...] | None = None


class PromptPipeline:
    def __init__(
        self,
        *,
        base_system_prompt: str | None = None,
        sections: Sequence[PromptSection] | None = None,
        providers: Sequence[ReminderProvider] = (),
    ) -> None:
        self._builder = SystemPromptBuilder(base_prompt=base_system_prompt, sections=sections)
        self._providers = list(providers)

    def with_provider(self, provider: ReminderProvider) -> "PromptPipeline":
        pipeline = copy(self)
        pipeline._providers = [*self._providers, provider]
        return pipeline

    def add_provider(self, provider: ReminderProvider) -> None:
        self._providers.append(provider)

    def build_system_prompt(self, environment: EnvironmentContext) -> str:
        return self._builder.build(environment)

    def assemble(
        self,
        *,
        environment: EnvironmentContext,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]] | None,
        context: PromptContext,
    ) -> AssembledPrompt:
        projected = tuple(message.model_copy(deep=True) for message in messages)
        if any(m.role == "user" or m.tool_uses() for m in projected):
            projected, _ = repair_message_chain(projected, for_request=True)
        prefix_blocks: list[TextBlock] = []
        suffix_blocks: list[TextBlock] = []
        for provider in self._providers:
            for reminder in provider.get_reminders(context):
                if wrapped := wrap_system_reminder(reminder.content):
                    blocks = prefix_blocks if reminder.placement == "prefix" else suffix_blocks
                    blocks.append(TextBlock(text=wrapped))

        user_messages = [message for message in projected if message.role == "user"]
        if user_messages:
            user_messages[0].content[:0] = prefix_blocks
            user_messages[-1].content.extend(suffix_blocks)

        return AssembledPrompt(
            system_prompt=self.build_system_prompt(environment),
            messages=projected,
            tools=tuple(tools) if tools else None,
        )
