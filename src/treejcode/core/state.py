"""Decisions over provider-independent turns."""

from collections.abc import Sequence
from enum import StrEnum

from treejcode.session.models import ContentBlock, ToolUseBlock


class TurnDecision(StrEnum):
    CONTINUE = "continue"
    TERMINAL = "terminal"


def classify_turn(blocks: Sequence[ContentBlock], stop_reason: str | None) -> TurnDecision:
    if any(isinstance(block, ToolUseBlock) for block in blocks):
        return TurnDecision.CONTINUE
    return TurnDecision.TERMINAL


def is_max_tokens_stop(stop_reason: str | None) -> bool:
    return stop_reason in ("max_tokens", "length")
