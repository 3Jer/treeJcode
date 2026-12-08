"""In-memory turn lifecycle and provider-independent stream accumulation."""

from __future__ import annotations

from treejcode.llm.base import (
    MessageDoneEvent,
    StreamEvent,
    TextDeltaEvent,
    ThinkingDeltaEvent,
    ThinkingSignatureEvent,
    UsageEvent,
)
from treejcode.session.models import ContentBlock, Message, TextBlock, ThinkingBlock, TokenUsage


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

    def begin_user_turn(self, text: str) -> Message:
        if self._has_pending_user:
            raise ValueError("A user turn is already pending.")
        message = Message.user_text(text)
        self._messages.append(message)
        return message.model_copy(deep=True)

    def commit_assistant_turn(
        self, blocks: list[ContentBlock], usage: TokenUsage | None = None
    ) -> Message:
        if not self._has_pending_user:
            raise ValueError("No pending user turn to answer.")

        message = Message(role="assistant", content=blocks).model_copy(deep=True)
        current = usage.model_copy() if usage is not None else TokenUsage()
        self._total_usage = TokenUsage(
            input_tokens=self._total_usage.input_tokens + current.input_tokens,
            output_tokens=self._total_usage.output_tokens + current.output_tokens,
        )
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
            block.text if isinstance(block, TextBlock) else block.thinking
            for block in partial_blocks
        ):
            self.commit_assistant_turn(partial_blocks, usage)
        else:
            self._messages.pop()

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
        return [self._blocks[index].model_copy() for index in sorted(self._blocks)]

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
