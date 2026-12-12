import asyncio
import os
import re
import stat
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from treejcode.config import CompactionConfig
from treejcode.session.models import Message, TextBlock, ToolResultBlock

from .tokens import TokenThresholds, estimate_text_tokens
from .tracker import FileAccessTracker


@dataclass(frozen=True, slots=True)
class CompactAttachment:
    label: str
    content: str
    source: str


@dataclass(frozen=True, slots=True)
class PostCompactContext:
    cwd: Path
    recent_messages: tuple[Message, ...]
    thresholds: TokenThresholds


class PostCompactAttachmentProvider(Protocol):
    async def collect(self, ctx: PostCompactContext) -> Sequence[CompactAttachment]: ...


def format_attachments(attachments: Sequence[CompactAttachment]) -> str:
    body = "\n\n".join(f"{a.label}\n{a.content}" for a in attachments)
    body = re.sub(r"<(/?post-compact-context)\s*>", r"&lt;\1&gt;", body, flags=re.I)
    return f"<post-compact-context>\n{body}\n</post-compact-context>"


def _read(path: Path, limit: int) -> str:
    try:
        if path.resolve() != path:
            return ""
        expected = path.stat()
        if not stat.S_ISREG(expected.st_mode):
            return ""
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), encoding="utf-8") as stream:
            if path.resolve() != path or not os.path.samestat(expected, os.fstat(stream.fileno())):
                return ""
            text = stream.read(limit * 4 + 1)
        return "" if "\x00" in text else text
    except (OSError, UnicodeError, RuntimeError):
        return ""


class RecentFilesAttachmentProvider:
    def __init__(self, tracker: FileAccessTracker, config: CompactionConfig) -> None:
        self._tracker = tracker
        self._config = config

    async def collect(self, ctx: PostCompactContext) -> Sequence[CompactAttachment]:
        remaining = self._config.reinject_total_max_tokens
        output = []
        retained = [
            b.text if isinstance(b, TextBlock) else b.content
            for m in ctx.recent_messages
            for b in m.content
            if isinstance(b, (ToolResultBlock, TextBlock))
        ]
        for path in self._tracker.recent_paths(self._config.reinject_max_files):
            limit = min(remaining, self._config.reinject_file_max_tokens)
            text = await asyncio.to_thread(_read, path, limit)
            if not text or any(
                text in block or text.rstrip("\n") == re.sub(r"^\d+: ", "", block, flags=re.M)
                for block in retained
            ):
                continue
            if estimate_text_tokens(text) > limit:
                if remaining < 512:
                    break
                notice = "\n[Truncated for post-compact context budget]"
                low, high = 0, len(text)
                while low + 1 < high:
                    mid = (low + high) // 2
                    if estimate_text_tokens(text[:mid] + notice) <= limit:
                        low = mid
                    else:
                        high = mid
                text = text[:low] + notice
            output.append(CompactAttachment(str(path), text, "recent_files"))
            remaining -= estimate_text_tokens(text)
        return output
