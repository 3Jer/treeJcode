"""Session-local tool output storage and per-turn inline budget."""

import asyncio
import hashlib
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from treejcode.config import CompactionConfig
from treejcode.session.models import ToolResultBlock


@dataclass(frozen=True, slots=True)
class SpillResult:
    content: str
    path: Path | None = None


def spill_root(config: CompactionConfig) -> Path:
    return config.spill_dir or Path(tempfile.gettempdir()) / "treejcode" / "tool-results"


def _safe_id(value: str) -> str:
    if re.fullmatch("[a-zA-Z0-9_-]{1,160}", value):
        return value
    return hashlib.sha256(value.encode()).hexdigest()[:24]


def _persist(config: CompactionConfig, session_id: str, tool_use_id: str, content: str) -> Path:
    root = spill_root(config)
    directory = root / _safe_id(session_id)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink() or root.is_symlink():
        raise OSError("Unsafe spill directory")
    path = directory / (_safe_id(tool_use_id) + ".txt")
    with path.open("x", encoding="utf-8") as stream:
        stream.write(content)
    return path


def format_persisted_output(
    tool_name: str, content: str, notice: str, config: CompactionConfig
) -> str:
    # Leave room for the envelope even with unusually low configured limits.
    preview = min(len(content) // 3, config.single_result_max_chars // 2)
    head = min(config.preview_head_chars, preview * 2 // 3)
    tail = min(config.preview_tail_chars, preview - head)
    return (
        f"<persisted-output>\nTool '{tool_name}' output exceeded the inline limit "
        f"({len(content):,} chars, {len(content.splitlines()):,} lines).\n{notice}\n\n"
        f"--- Preview (first {head:,} chars) ---\n{content[:head]}\n\n"
        f"... [{len(content) - head - tail:,} chars omitted] ...\n\n"
        f"--- Preview (last {tail:,} chars) ---\n"
        f"{content[len(content) - tail :]}\n</persisted-output>"
    )


def _keep_inline(tool_name: str, content: str) -> bool:
    # SOPs have their own byte cap and can disable ReadFile for the whole turn.
    return tool_name == "ReadFile" or (tool_name == "LoadSkill" and content.startswith("<skill "))


async def spill_single_result(
    tool_name: str,
    content: str,
    *,
    config: CompactionConfig,
    session_id: str,
    tool_use_id: str,
    force: bool = False,
) -> SpillResult:
    if (
        not config.spill_enabled
        or _keep_inline(tool_name, content)
        or (not force and len(content) <= config.single_result_max_chars)
    ):
        return SpillResult(content)
    try:
        path = await asyncio.to_thread(_persist, config, session_id, tool_use_id, content)
        notice = (
            f"Full output saved to: {path}\n"
            f'Use ReadFile(path="{path}", offset=..., limit=...) to inspect specific sections.'
        )
    except (OSError, UnicodeError) as exc:
        path = None
        notice = f"[Disk persistence unavailable: {exc}]"
    return SpillResult(format_persisted_output(tool_name, content, notice, config), path)


async def enforce_turn_result_budget(
    blocks: Sequence[ToolResultBlock],
    names: Mapping[str, str],
    *,
    config: CompactionConfig,
    session_id: str,
) -> list[ToolResultBlock]:
    output = list(blocks)
    total = sum(len(b.content) for b in blocks)
    if not config.spill_enabled or total <= config.turn_results_max_chars:
        return output
    for index, block in sorted(
        enumerate(blocks), key=lambda pair: len(pair[1].content), reverse=True
    ):
        name = names[block.tool_use_id]
        if _keep_inline(name, block.content) or block.content.startswith("<persisted-output>"):
            continue
        result = await spill_single_result(
            name,
            block.content,
            config=config,
            session_id=session_id,
            tool_use_id=block.tool_use_id,
            force=True,
        )
        if len(result.content) < len(block.content):
            output[index] = block.model_copy(update={"content": result.content})
            total += len(result.content) - len(block.content)
        if total <= config.turn_results_max_chars:
            break
    return output
