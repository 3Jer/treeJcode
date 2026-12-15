"""Deliver synchronously before awaiting best-effort audit logging."""

import asyncio
import contextlib
import json
import os
from collections.abc import Collection
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from treejcode._disk import check_directory, check_open_file, finish_io

from .models import MessageKind, TeamError, TeamMessage, now_ms


class TeamMessageBus:
    def __init__(
        self,
        events_log_path: Path | None,
        *,
        max_message_chars: int = 16000,
        anchor: Path | None = None,
    ) -> None:
        self._path = events_log_path
        self._anchor = anchor
        self._limit = max_message_chars
        self._lock = asyncio.Lock()
        self._queues: dict[str, list[TeamMessage]] = {"lead": []}
        self._lead_event = asyncio.Event()
        self._wake_events: dict[str, asyncio.Event] = {}

    @property
    def lead_event(self) -> asyncio.Event:
        return self._lead_event

    def register(self, name: str) -> asyncio.Event:
        if name in self._queues:
            raise TeamError(f"Duplicate member: {name}")
        self._queues[name] = []
        self._wake_events[name] = asyncio.Event()
        return self._wake_events[name]

    def unregister(self, name: str) -> None:
        self._wake_events.pop(name).set()
        self._queues.pop(name)
        self._lead_event.set()

    def _append(self, messages: list[TeamMessage]) -> None:
        path = self._path
        if path is None:
            return
        if self._anchor:
            check_directory(self._anchor, path.parent)
        path.parent.mkdir(parents=True, exist_ok=True)
        flags = (
            os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
        )
        with os.fdopen(os.open(path, flags, 0o600), "a", encoding="utf-8") as f:
            check_open_file(f.fileno())
            for message in messages:
                f.write(json.dumps(asdict(message)) + "\n")

    async def send(
        self, sender: str, recipient: str, content: str, *, kind: MessageKind = "message"
    ) -> None:
        if not content.strip() or (kind == "message" and len(content) > self._limit):
            raise TeamError(f"Message must contain 1 to {self._limit} characters")
        if sender == recipient:
            raise TeamError("Cannot message yourself")
        if sender not in self._queues:
            raise TeamError(f"Unknown sender: {sender}")
        if recipient == "*":
            if sender != "lead":
                raise TeamError("Only lead can broadcast")
            targets = tuple(self._wake_events)
            if not targets:
                raise TeamError("No active teammates")
        elif recipient not in self._queues:
            raise TeamError(f"Unknown or stopped teammate: {recipient}")
        else:
            targets = (recipient,)
        messages = []
        for target in targets:
            message = TeamMessage("msg_" + uuid4().hex[:8], sender, target, content, now_ms(), kind)
            self._queues[target].append(message)
            self._wake_events.get(target, self._lead_event).set()
            messages.append(message)
        if self._path:
            async with self._lock:
                with contextlib.suppress(OSError):
                    await finish_io(lambda: self._append(messages))

    def peek_unread(self, recipient: str) -> tuple[TeamMessage, ...]:
        return tuple(self._queues[recipient])

    def acknowledge(self, recipient: str, message_ids: Collection[str]) -> None:
        self._queues[recipient] = [m for m in self._queues[recipient] if m.id not in message_ids]
        if not self._queues[recipient]:
            self._wake_events.get(recipient, self._lead_event).clear()

    def take_all_unread(self, recipient: str) -> tuple[TeamMessage, ...]:
        messages = self.peek_unread(recipient)
        self._queues[recipient].clear()
        self._wake_events.get(recipient, self._lead_event).clear()
        return messages
