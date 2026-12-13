from collections import OrderedDict

from treejcode.config import SkillConfig
from treejcode.core.compaction.attachments import CompactAttachment, PostCompactContext
from treejcode.core.compaction.tokens import estimate_text_tokens
from treejcode.session.models import TextBlock, ToolResultBlock

from .manager import SkillManager
from .models import SkillError


class ActivatedSkillTracker:
    def __init__(self) -> None:
        self._active: OrderedDict[str, None] = OrderedDict()

    def record(self, name: str) -> None:
        self._active[name] = None
        self._active.move_to_end(name)

    def recent_names(self) -> tuple[str, ...]:
        return tuple(reversed(self._active))

    def clear(self) -> None:
        self._active.clear()


def _truncate(text: str, limit: int) -> str:
    if estimate_text_tokens(text) <= limit:
        return text
    suffix = "\n[Truncated for post-compact skill budget]"
    low, high = 0, len(text)
    while low + 1 < high:
        mid = (low + high) // 2
        if estimate_text_tokens(text[:mid] + suffix) <= limit:
            low = mid
        else:
            high = mid
    return text[:low] + suffix


class SkillAttachmentProvider:
    def __init__(
        self, manager: SkillManager, tracker: ActivatedSkillTracker, config: SkillConfig
    ) -> None:
        self._manager = manager
        self._tracker = tracker
        self._config = config

    async def collect(self, ctx: PostCompactContext) -> list[CompactAttachment]:
        recent = [
            b.text if isinstance(b, TextBlock) else b.content
            for msg in ctx.recent_messages
            for b in msg.content
            if isinstance(b, (TextBlock, ToolResultBlock))
        ]
        remaining = self._config.reinject_total_max_tokens
        output = []
        for name in self._tracker.recent_names():
            if remaining < 512:
                break
            if any(f'<skill name="{name}"' in text for text in recent):
                continue
            try:
                doc = await self._manager.load_document(name)
            except (SkillError, OSError):
                continue
            if doc.metadata.mode != "inline":
                continue
            content = _truncate(
                self._manager.format_skill_prompt(doc),
                min(remaining, self._config.reinject_skill_max_tokens),
            )
            output.append(CompactAttachment(f"Skill: {name}", content, "skills"))
            remaining -= estimate_text_tokens(content)
        return output
