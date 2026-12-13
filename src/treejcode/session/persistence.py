"""Project-scoped session lifecycle, summaries and retention."""

import asyncio
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from treejcode._disk import check_directory, is_private_file
from treejcode.config import SecurityConfig, SessionConfig
from treejcode.session.models import Message, TokenUsage
from treejcode.session.recovery import RecoveredSession, load_and_recover_session
from treejcode.session.store import (
    RECORD_ADAPTER,
    SESSION_ID_RE,
    CompactionRecord,
    InvalidSessionIdError,
    MessageRecord,
    RollbackRecord,
    SessionLogWriter,
    SessionMetaRecord,
    generate_session_id,
    now_ms,
)


@dataclass
class ActiveSession:
    session_id: str
    writer: SessionLogWriter
    clock: Callable[[], int]

    @property
    def path(self) -> Path:
        return self.writer.path

    async def append_message(self, message: Message, usage: TokenUsage | None = None) -> None:
        await self.writer.append(MessageRecord(ts=self.clock(), message=message, usage=usage))

    async def append_compaction(
        self, trigger: str, strategy: str, messages: Sequence[Message]
    ) -> None:
        await self.writer.append(
            CompactionRecord(
                ts=self.clock(), trigger=trigger, strategy=strategy, messages=list(messages)
            )
        )

    async def append_rollback(self, count: int = 1, reason: str = "aborted") -> None:
        await self.writer.append(RollbackRecord(ts=self.clock(), count=count, reason=reason))


@dataclass(frozen=True)
class SessionSummary:
    session_id: str
    last_active_ms: int
    message_count: int
    preview: str


def _reverse_lines(path: Path) -> Iterator[bytes]:
    with path.open("rb") as stream:
        pos = stream.seek(0, 2)
        tail = b""
        while pos:
            size = min(pos, 8192)
            pos -= size
            stream.seek(pos)
            chunks = (stream.read(size) + tail).split(b"\n")
            tail = chunks[0]
            yield from reversed(chunks[1:])
        yield tail


def _last_active(path: Path) -> int:
    for line in _reverse_lines(path):
        if not line.strip():
            continue
        try:
            record = RECORD_ADAPTER.validate_json(line)
        except ValidationError:
            continue
        return record.created_at_ms if isinstance(record, SessionMetaRecord) else record.ts
    return path.stat().st_mtime_ns // 1_000_000


def _summary(path: Path, active: int) -> SessionSummary:
    count = 0
    preview = ""
    with path.open("rb") as stream:
        for line in stream:
            try:
                record = RECORD_ADAPTER.validate_json(line)
            except ValidationError:
                continue
            if isinstance(record, MessageRecord):
                count += 1
                if not preview and record.message.role == "user":
                    preview = " ".join(record.message.text_content().split())[:80]
    return SessionSummary(path.stem, active, count, preview)


class SessionManager:
    def __init__(
        self,
        cwd: Path,
        security_config: SecurityConfig,
        session_config: SessionConfig,
        *,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self.cwd = cwd
        self._dir = cwd / security_config.project_config_dir_name / "sessions"
        self.config = session_config
        self.clock = clock or now_ms

    @property
    def sessions_dir(self) -> Path:
        return self._dir

    def _path(self, session_id: str) -> Path:
        if not SESSION_ID_RE.fullmatch(session_id):
            raise InvalidSessionIdError(f"Invalid session ID: {session_id!r}")
        return self.sessions_dir / f"{session_id}.jsonl"

    def _scan(self) -> Iterator[tuple[Path, int]]:
        check_directory(self.cwd, self.sessions_dir)
        for path in self.sessions_dir.glob("*.jsonl"):
            if SESSION_ID_RE.fullmatch(path.stem) and is_private_file(path):
                try:
                    yield path, _last_active(path)
                except FileNotFoundError:
                    continue

    async def create_session(self, *, provider: str = "", model: str = "") -> ActiveSession:
        timestamp = self.clock()
        while True:
            sid = generate_session_id(timestamp)
            writer = SessionLogWriter(self.cwd, self._path(sid))
            try:
                await writer.append(
                    SessionMetaRecord(
                        session_id=sid,
                        cwd=str(self.cwd),
                        created_at_ms=timestamp,
                        provider=provider,
                        model=model,
                    )
                )
            except FileExistsError as exc:
                if exc.filename != str(writer.path):
                    raise
                continue
            return ActiveSession(sid, writer, self.clock)

    async def resume_session(
        self, session_id: str | None = None
    ) -> tuple[ActiveSession, RecoveredSession]:
        def find() -> Path:
            if session_id is None:
                if item := max(self._scan(), key=lambda item: (item[1], item[0]), default=None):
                    return item[0]
                raise FileNotFoundError("No saved sessions found.")
            path = self._path(session_id)
            check_directory(self.cwd, path.parent)
            if not is_private_file(path):
                raise FileNotFoundError(f"Session not found: {session_id}")
            return path

        path = await asyncio.to_thread(find)
        recovered = await load_and_recover_session(
            path, now_ms=self.clock(), stale_hours=self.config.stale_hours
        )
        return ActiveSession(path.stem, SessionLogWriter(self.cwd, path), self.clock), recovered

    async def list_sessions(self) -> list[SessionSummary]:
        def summaries() -> list[SessionSummary]:
            return sorted(
                (_summary(p, t) for p, t in self._scan()),
                key=lambda row: (row.last_active_ms, row.session_id),
                reverse=True,
            )

        return await asyncio.to_thread(summaries)

    async def delete_session(self, session_id: str) -> bool:
        path = self._path(session_id)

        def delete() -> bool:
            check_directory(self.cwd, path.parent)
            try:
                path.unlink()
            except FileNotFoundError:
                return False
            return True

        return await asyncio.to_thread(delete)

    async def cleanup_expired(self, *, keep_session_id: str | None = None) -> list[str]:
        if not self.config.retention_days:
            return []
        cutoff = self.clock() - self.config.retention_days * 86_400_000

        def cleanup() -> list[str]:
            removed = []
            for path, ts in self._scan():
                if ts < cutoff and path.stem != keep_session_id:
                    path.unlink(missing_ok=True)
                    removed.append(path.stem)
            return sorted(removed)

        return await asyncio.to_thread(cleanup)

    async def count_sessions_since(self, since_ms: int) -> int:
        return await asyncio.to_thread(lambda: sum(t >= since_ms for _, t in self._scan()))
