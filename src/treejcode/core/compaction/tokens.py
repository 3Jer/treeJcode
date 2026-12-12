import json
from collections.abc import Sequence
from dataclasses import dataclass
from math import ceil
from typing import Any

from treejcode.config import CompactionConfig
from treejcode.session.models import Message, TextBlock, ThinkingBlock, TokenUsage, ToolUseBlock

type Tools = Sequence[dict[str, Any]] | None


@dataclass(frozen=True, slots=True)
class TokenThresholds:
    context_window: int
    summary_reserve: int
    effective_window: int
    safety_buffer: int
    force_buffer: int
    auto_compact_threshold: int
    force_compact_threshold: int
    keep_recent_tokens: int


def compute_thresholds(context_window: int, config: CompactionConfig) -> TokenThresholds:
    reserve = min(config.summary_output_reserve, max(512, int(context_window * 0.25)))
    effective = max(1, context_window - reserve)
    safety = min(config.safety_buffer_tokens, max(128, int(effective * 0.15)))
    force = min(config.force_buffer_tokens, max(64, int(effective * 0.05)), max(0, safety - 1))
    auto = max(1, effective - safety)
    keep = min(config.keep_recent_tokens, max(512, int(effective * 0.15)))
    return TokenThresholds(
        context_window, reserve, effective, safety, force, auto, max(auto, effective - force), keep
    )


def estimate_text_tokens(text: str) -> int:
    ascii_count = len(text.encode("ascii", "ignore"))
    return ceil(ascii_count / 3.5 + (len(text) - ascii_count) / 1.5)


def estimate_message_tokens(message: Message) -> int:
    tokens = 4
    for block in message.content:
        if isinstance(block, TextBlock):
            text = block.text
        elif isinstance(block, ThinkingBlock):
            text = "" if block.is_partial else block.thinking
        elif isinstance(block, ToolUseBlock):
            text = block.name + json.dumps(block.input, ensure_ascii=False)
        else:
            text = block.content
        tokens += estimate_text_tokens(text)
    return tokens


def estimate_messages_tokens(messages: Sequence[Message]) -> int:
    return sum(map(estimate_message_tokens, messages))


def estimate_prompt_tokens(
    system_prompt: str | None, messages: Sequence[Message], tools: Tools
) -> int:
    return (
        estimate_text_tokens(system_prompt or "")
        + estimate_messages_tokens(messages)
        + (estimate_text_tokens(json.dumps(tools, ensure_ascii=False)) if tools else 0)
    )


class ContextTokenTracker:
    def __init__(self) -> None:
        self._baseline_tokens: int | None = None
        self._baseline_message_count = 0

    def record_api_usage(self, usage: TokenUsage, message_count_at_request: int) -> None:
        if usage.context_tokens > 0:
            self._baseline_tokens = usage.context_tokens
            self._baseline_message_count = message_count_at_request

    def reset_after_compaction(
        self, messages: Sequence[Message], *, system_prompt: str = "", tools: Tools = None
    ) -> None:
        self._baseline_tokens = None
        self._baseline_message_count = 0

    def estimate_current_tokens(
        self, messages: Sequence[Message], *, system_prompt: str = "", tools: Tools = None
    ) -> int:
        if self._baseline_tokens is not None and len(messages) >= self._baseline_message_count:
            return self._baseline_tokens + estimate_messages_tokens(
                messages[self._baseline_message_count :]
            )
        return estimate_prompt_tokens(system_prompt, messages, tools)
