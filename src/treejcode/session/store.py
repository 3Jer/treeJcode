"""Typed append-only session records."""

import asyncio
import json
import re
import secrets
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field, TypeAdapter

from treejcode._disk import check_directory, check_open_file, finish_io, is_private_file
from treejcode.session.models import Message, ThinkingBlock, TokenUsage

SESSION_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$", re.ASCII)


class InvalidSessionIdError(ValueError):
    """An untrusted session identifier is invalid."""


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def generate_session_id(timestamp: int) -> str:
    stamp = datetime.fromtimestamp(timestamp / 1000, UTC)
    return f"{stamp:%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"


# Limit replay to millisecond values representable as UTC calendar dates.
type TimestampMs = Annotated[int, Field(ge=-62135596800000, le=253402300799999)]


class SessionMetaRecord(BaseModel):
    type: Literal["session_meta"] = "session_meta"
    schema_version: int = 1
    session_id: str
    cwd: str
    created_at_ms: TimestampMs
    provider: str = ""
    model: str = ""


class MessageRecord(BaseModel):
    type: Literal["message"] = "message"
    ts: TimestampMs
    message: Message
    usage: TokenUsage | None = None


class CompactionRecord(BaseModel):
    type: Literal["compaction"] = "compaction"
    ts: TimestampMs
    trigger: str
    strategy: str
    messages: list[Message]


class RollbackRecord(BaseModel):
    type: Literal["rollback"] = "rollback"
    ts: TimestampMs
    count: int = Field(default=1, ge=1)
    reason: str = "aborted"


type SessionRecord = Annotated[
    SessionMetaRecord | MessageRecord | CompactionRecord | RollbackRecord,
    Field(discriminator="type"),
]

RECORD_ADAPTER = TypeAdapter(SessionRecord)


def _encode(record: SessionRecord) -> bytes:
    # is_partial is intentionally excluded from provider serialization. Persist
    # it here so a resumed request still filters interrupted thinking blocks.
    payload = record.model_dump(mode="json")

    def preserve(message: Message, encoded: dict) -> None:
        for block, item in zip(message.content, encoded["content"], strict=True):
            if isinstance(block, ThinkingBlock) and block.is_partial:
                item["is_partial"] = True

    if isinstance(record, MessageRecord):
        preserve(record.message, payload["message"])
    elif isinstance(record, CompactionRecord):
        for message, item in zip(record.messages, payload["messages"], strict=True):
            preserve(message, item)
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()


class SessionLogWriter:
    def __init__(self, cwd: Path, path: Path) -> None:
        self.cwd = cwd
        self.path = path
        self._lock = asyncio.Lock()

    async def append(self, record: SessionRecord) -> None:
        def write() -> None:
            path = self.path
            check_directory(self.cwd, path.parent)
            create = isinstance(record, SessionMetaRecord)
            if create:
                path.parent.mkdir(parents=True, exist_ok=True)
            elif not is_private_file(path):
                raise OSError("Refusing to append to a missing or linked session")
            with path.open("xb" if create else "a+b") as stream:
                check_open_file(stream.fileno())
                prefix = b""
                if not create and stream.tell():
                    stream.seek(-1, 2)
                    if stream.read(1) != b"\n":
                        prefix = b"\n"
                stream.write(prefix + _encode(record) + b"\n")
                stream.flush()

        async with self._lock:
            await finish_io(write)
