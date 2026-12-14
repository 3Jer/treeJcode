"""In-memory turn lifecycle and provider-independent stream accumulation."""

from __future__ import annotations

from collections.abc import Sequence
from copy import deepcopy

from treejcode.llm.base import (
    MessageDoneEvent,
    StreamEvent,
    TextDeltaEvent,
    ThinkingDeltaEvent,
    ThinkingSignatureEvent,
    ToolUseEvent,
    UsageEvent,
)
from treejcode.session.models import (
    ContentBlock,
    Message,
    TextBlock,
    ThinkingBlock,
    TokenUsage,
    ToolResultBlock,
    ToolUseBlock,
)


class ConversationManager:
    def __init__(self) -> None:
        self._messages: list[Message] = []
        self._last_usage = TokenUsage()
        self._total_usage = TokenUsage()

    @property
    def messages(self) -> tuple[Message, ...]:
        return tuple(message.model_copy(deep=True) for message in self._messages)

    @property
    def last_usage(self) -> TokenUsage:
        return self._last_usage.model_copy()

    @property
    def total_usage(self) -> TokenUsage:
        return self._total_usage.model_copy()

    @property
    def has_pending_user_turn(self) -> bool:
        return self._has_pending_user

    def validate_user_turn(self) -> None:
        if self._has_pending_user:
            raise ValueError("A user turn is already pending.")
        if self._messages and self._messages[-1].tool_uses():
            raise ValueError("Submit tool results before starting a new user turn.")

    def begin_user_turn(self, text: str) -> Message:
        self.validate_user_turn()
        message = Message.user_text(text)
        self._messages.append(message)
        return message.model_copy(deep=True)

    def add_tool_results(self, results: Sequence[ToolResultBlock]) -> Message:
        message = Message.tool_results(results)
        previous = self._messages[-1] if self._messages else None
        if previous is None or previous.role != "assistant" or not previous.tool_uses():
            raise ValueError("Tool results require a preceding assistant turn with tool calls.")

        expected = [call.id for call in previous.tool_uses()]
        actual = [result.tool_use_id for result in results]
        if (
            len(set(expected)) != len(expected)
            or len(set(actual)) != len(actual)
            or set(expected) != set(actual)
        ):
            raise ValueError("Tool results must match each preceding tool call ID exactly once.")

        self._messages.append(message.model_copy(deep=True))
        return message.model_copy(deep=True)

    def commit_assistant_turn(
        self, blocks: list[ContentBlock], usage: TokenUsage | None = None
    ) -> Message:
        if not self._has_pending_user:
            raise ValueError("No pending user turn to answer.")

        message = Message(role="assistant", content=blocks).model_copy(deep=True)
        current = usage.model_copy() if usage is not None else TokenUsage()
        self.record_usage(current)
        self._last_usage = current
        self._messages.append(message)
        return message.model_copy(deep=True)

    def abort_pending_turn(
        self,
        partial_blocks: list[ContentBlock] | None = None,
        usage: TokenUsage | None = None,
    ) -> None:
        if not self._has_pending_user:
            return
        if partial_blocks and any(
            isinstance(block, ToolUseBlock)
            or (isinstance(block, TextBlock) and block.text)
            or (isinstance(block, ThinkingBlock) and block.thinking)
            for block in partial_blocks
        ):
            self.commit_assistant_turn(partial_blocks, usage)
        else:
            self._messages.pop()

    def record_usage(self, usage: TokenUsage) -> None:
        self._total_usage = self._total_usage + usage

    def replace_messages(self, messages: Sequence[Message]) -> tuple[Message, ...]:
        expected: set[str] = set()
        for index, message in enumerate(messages):
            if message.role != ("user" if index % 2 == 0 else "assistant"):
                raise ValueError("Replacement must alternate roles starting with user.")
            results = [b.tool_use_id for b in message.content if isinstance(b, ToolResultBlock)]
            if len(results) != len(expected) or set(results) != expected:
                raise ValueError("Unmatched tool results.")
            calls = message.tool_uses()
            expected = {c.id for c in calls}
            if len(expected) != len(calls) or (calls and message.role != "assistant"):
                raise ValueError("Invalid tool calls.")
        if not messages or expected:
            raise ValueError("Empty history or pending tool calls.")
        self._messages = [m.model_copy(deep=True) for m in messages]
        self._last_usage = TokenUsage()
        return self.messages

    def restore_messages(
        self, messages: Sequence[Message], *, total_usage: TokenUsage | None = None
    ) -> tuple[Message, ...]:
        if messages:
            self.replace_messages(messages)
        else:
            self.clear()
        self._total_usage = total_usage.model_copy() if total_usage else TokenUsage()
        return self.messages

    def clear(self) -> None:
        self._messages.clear()
        self._last_usage = TokenUsage()
        self._total_usage = TokenUsage()

    @property
    def _has_pending_user(self) -> bool:
        return bool(self._messages and self._messages[-1].role == "user")


class StreamTurnAccumulator:
    def __init__(self) -> None:
        self._blocks: dict[int, ContentBlock] = {}
        self._usage = TokenUsage()
        self.stop_reason: str | None = None

    @property
    def blocks(self) -> list[ContentBlock]:
        return [self._blocks[index].model_copy(deep=True) for index in sorted(self._blocks)]

    @property
    def usage(self) -> TokenUsage:
        return self._usage.model_copy()

    def consume(self, event: StreamEvent) -> None:
        match event:
            case TextDeltaEvent(delta=delta, block_index=index):
                block = self._blocks.get(index)
                if block is None:
                    self._blocks[index] = TextBlock(text=delta)
                elif isinstance(block, TextBlock):
                    block.text += delta
                else:
                    raise ValueError(f"Stream block {index} changed type to text.")
            case ThinkingDeltaEvent(delta=delta, block_index=index):
                self._thinking_at(index).thinking += delta
            case ThinkingSignatureEvent(signature=signature, block_index=index):
                thinking = self._thinking_at(index)
                thinking.signature = (thinking.signature or "") + signature
            case ToolUseEvent(id=call_id, name=name, input=params, block_index=index):
                if index in self._blocks:
                    raise ValueError(f"Stream block {index} is already populated.")
                self._blocks[index] = ToolUseBlock(id=call_id, name=name, input=deepcopy(params))
            case UsageEvent(usage=usage):
                self._usage = usage.model_copy()
            case MessageDoneEvent(stop_reason=stop_reason):
                self.stop_reason = stop_reason

    def _thinking_at(self, index: int) -> ThinkingBlock:
        block = self._blocks.get(index)
        if block is None:
            block = ThinkingBlock(thinking="")
            self._blocks[index] = block
        if not isinstance(block, ThinkingBlock):
            raise ValueError(f"Stream block {index} changed type to thinking.")
        return block
