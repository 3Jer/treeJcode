"""Tolerant read-only replay and repair of provider-neutral histories."""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from treejcode.session.models import Message, TokenUsage, ToolResultBlock, ToolUseBlock
from treejcode.session.store import (
    RECORD_ADAPTER,
    CompactionRecord,
    MessageRecord,
    RollbackRecord,
    SessionMetaRecord,
)
from treejcode.session.store import (
    now_ms as current_ms,
)

_INTERRUPTED = (
    "Tool execution was interrupted before completion. "
    "Verify any partial side effects before proceeding."
)


@dataclass(frozen=True)
class RepairStats:
    repaired_tool_calls: int = 0


@dataclass(frozen=True)
class RecoveredSession:
    messages: tuple[Message, ...]
    total_usage: TokenUsage
    created_at_ms: int
    last_active_ms: int
    corrupted_lines: int = 0
    repaired_tool_calls: int = 0
    elapsed_hours: float = 0
    is_stale: bool = False


def repair_message_chain(
    messages: Sequence[Message], *, for_request: bool = False
) -> tuple[tuple[Message, ...], RepairStats]:
    history: list[Message] = []
    pending: dict[str, None] = {}
    repaired = 0

    def finish_calls(message: Message | None) -> None:
        nonlocal repaired
        blocks = []
        extra = []
        if message is not None:
            for block in message.content:
                if isinstance(block, ToolResultBlock):
                    if block.tool_use_id in pending:
                        del pending[block.tool_use_id]
                        blocks.append(block)
                elif not isinstance(block, ToolUseBlock):
                    extra.append(block)
        repaired += len(pending)
        blocks.extend(
            ToolResultBlock(tool_use_id=key, content=_INTERRUPTED, is_error=True) for key in pending
        )
        history.append(Message(role="user", content=[*blocks, *extra]))
        pending.clear()

    for message in messages:
        if pending:
            if message.role == "user" and any(
                isinstance(b, ToolResultBlock) for b in message.content
            ):
                finish_calls(message)
                continue
            finish_calls(None)
        if not history and message.role == "assistant":
            continue
        content = []
        for block in message.content:
            if isinstance(block, ToolResultBlock):
                continue
            if isinstance(block, ToolUseBlock):
                if message.role != "assistant" or block.id in pending:
                    continue
                pending[block.id] = None
            content.append(block)
        if not content and message.content:
            continue
        if history and history[-1].role == message.role:
            if message.role == "user" and any(
                isinstance(b, ToolResultBlock) for b in history[-1].content
            ):
                history.append(Message.assistant_text("[Previous response missing or interrupted]"))
            elif message.role == "assistant" and pending:
                history.append(Message.user_text("[Previous user turn missing or interrupted]"))
            else:
                history[-1].content.extend(content)
                continue
        history.append(Message(role=message.role, content=content))
    if pending:
        finish_calls(None)
    if not for_request and history and history[-1].role == "user":
        history.append(Message.assistant_text("[Previous turn was interrupted]"))
    return tuple(history), RepairStats(repaired)


def _replay(path: Path, now: int, stale_hours: float) -> RecoveredSession:
    messages = []
    usage = TokenUsage()
    created = last = None
    corrupted = 0
    with path.open("rb") as stream:
        for line in stream:
            if not line.strip():
                continue
            try:
                record = RECORD_ADAPTER.validate_json(line)
            except ValidationError:
                corrupted += 1
                continue
            if isinstance(record, SessionMetaRecord):
                created = record.created_at_ms
                continue
            if created is None:
                created = record.ts
            last = record.ts if last is None else max(record.ts, last)
            if isinstance(record, MessageRecord):
                messages.append(record.message)
                if record.usage:
                    usage += record.usage
            elif isinstance(record, CompactionRecord):
                messages = list(record.messages)
            elif isinstance(record, RollbackRecord):
                for _ in range(record.count):
                    if not messages or messages[-1].role != "user":
                        break
                    messages.pop()
    if last is None:
        last = created if created is not None else path.stat().st_mtime_ns // 1_000_000
    history, stats = repair_message_chain(messages)
    elapsed = max(0, now - last) / 3_600_000
    return RecoveredSession(
        history,
        usage,
        created if created is not None else last,
        last,
        corrupted,
        stats.repaired_tool_calls,
        elapsed,
        bool(history) and elapsed > stale_hours,
    )


async def load_and_recover_session(
    path: Path, *, now_ms: int | None = None, stale_hours: float = 24.0
) -> RecoveredSession:
    return await asyncio.to_thread(
        _replay, path, current_ms() if now_ms is None else now_ms, stale_hours
    )
