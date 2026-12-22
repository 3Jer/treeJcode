"""Atomic history compaction with bounded provider retries."""

from collections.abc import Awaitable, Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from treejcode.config import CompactionConfig
from treejcode.core._cancellation import Cancellation, RunCancelled
from treejcode.core.events import CompactionStrategy, CompactionTrigger
from treejcode.core.prompt import AssembledPrompt
from treejcode.llm.base import (
    ErrorEvent,
    LLMClient,
    MessageDoneEvent,
    TextDeltaEvent,
    ToolUseEvent,
    UsageEvent,
)
from treejcode.session.manager import ConversationManager
from treejcode.session.models import Message, TextBlock, TokenUsage, ToolResultBlock

from .attachments import (
    CompactAttachment,
    PostCompactAttachmentProvider,
    PostCompactContext,
    RecentFilesAttachmentProvider,
    format_attachments,
)
from .prompt import build_compaction_instruction, extract_summary, transcript
from .tokens import (
    ContextTokenTracker,
    compute_thresholds,
    estimate_messages_tokens,
    estimate_prompt_tokens,
)
from .tracker import FileAccessTracker

type CompactionOutcome = Literal["completed", "failed", "skipped"]
type Group = tuple[Message, ...]


@dataclass(frozen=True, slots=True)
class CompactionResult:
    status: CompactionOutcome
    trigger: CompactionTrigger
    tokens_before: int
    tokens_after: int
    messages_before: int
    messages_after: int
    strategy: CompactionStrategy | None = None
    reinjected_files: tuple[str, ...] = ()
    reason: str = ""
    usage: TokenUsage | None = None


def partition_atomic_groups(messages: Sequence[Message]) -> list[Group]:
    groups = []
    index = 0
    while index < len(messages):
        msg = messages[index]
        if msg.tool_uses():
            if index + 1 == len(messages):
                raise ValueError("Missing tool results.")
            groups.append((msg, messages[index + 1]))
            index += 2
        else:
            groups.append((msg,))
            index += 1
    return groups


def _split(messages: Group, limit: int, required: bool) -> tuple[Group, Group]:
    groups = partition_atomic_groups(messages)
    start = len(messages)
    used = 0
    for group in reversed(groups):
        used += estimate_messages_tokens(group)
        if start < len(messages) and used > limit:
            break
        start -= len(group)
    if not start and required:
        start = len(groups[0])
    return messages[:start], messages[start:]


def _assemble(
    summary: str, attachments: Sequence[CompactAttachment], recent: Group, pending: bool
) -> Group:
    opening = Message.user_text(
        f"<compaction-summary>\n{summary}\n</compaction-summary>\n\n"
        "Continue the session using this handoff summary and the preserved recent messages below. "
        "Re-read files with ReadFile if you need details not present here."
    )
    if attachments:
        opening.content.append(TextBlock(text=format_attachments(attachments)))
    if (recent and recent[0].role == "user") or (not recent and not pending):
        ack = Message.assistant_text(
            "Understood. I have reviewed the session summary and will continue from here."
        )
        return (opening, ack, *recent)
    return (opening, *recent)


class _SummaryError(Exception):
    pass


class ContextCompactor:
    def __init__(
        self,
        client: LLMClient,
        conversation: ConversationManager,
        *,
        cwd: Path,
        config: CompactionConfig,
        context_window_tokens: int,
        model_override: str | None = None,
        pre_compact: Callable[[CompactionTrigger], Awaitable[None]] | None = None,
        attachment_providers: Sequence[PostCompactAttachmentProvider] | None = None,
    ) -> None:
        self.pre_compact = pre_compact
        self.client = client
        self._model_override = model_override
        self.conversation = conversation
        self.config = config
        self.cwd = cwd
        self.thresholds = compute_thresholds(context_window_tokens, config)
        self.token_tracker = ContextTokenTracker()
        self.file_tracker = FileAccessTracker()
        self.providers = (
            tuple(attachment_providers)
            if attachment_providers is not None
            else (RecentFilesAttachmentProvider(self.file_tracker, config),)
        )
        self.consecutive_failures = 0
        self._original_request: str | None = None

    def reset(self) -> None:
        # Attachment providers retain the original tracker across sessions.
        self.file_tracker.clear()
        self.token_tracker.reset()
        self.consecutive_failures = 0
        self._original_request = None

    @property
    def circuit_open(self) -> bool:
        return self.consecutive_failures >= self.config.max_consecutive_failures

    def estimate(self, prompt: AssembledPrompt) -> int:
        return self.token_tracker.estimate_current_tokens(
            prompt.messages, system_prompt=prompt.system_prompt, tools=prompt.tools
        )

    def trigger_for(self, prompt: AssembledPrompt) -> CompactionTrigger | None:
        if not self.config.enabled:
            return None
        tokens = self.estimate(prompt)
        if tokens < self.thresholds.auto_compact_threshold:
            return None
        # A fixed prefix alone can exhaust a tiny window. Preserve the only
        # pending request when there is no history to reclaim.
        message_tokens = estimate_messages_tokens(prompt.messages)
        if len(prompt.messages) == 1 and message_tokens < self.thresholds.auto_compact_threshold:
            return None
        if tokens >= self.thresholds.force_compact_threshold:
            return "force"
        if (
            not self.circuit_open
            and len(prompt.messages) > 1
            and message_tokens > self.thresholds.keep_recent_tokens
        ):
            return "auto"
        return None

    async def compact(
        self,
        prompt: AssembledPrompt,
        trigger: CompactionTrigger,
        cancellation: Cancellation,
        *,
        instructions: str | None = None,
        on_compacted: Callable[[CompactionTrigger, CompactionStrategy, Group], Awaitable[None]]
        | None = None,
    ) -> CompactionResult:
        cancellation.check()
        if self.pre_compact:
            try:
                await cancellation.wait(self.pre_compact(trigger))
            except RunCancelled:
                raise
            except Exception:
                # Optional automation must not prevent context recovery.
                pass
        messages = self.conversation.messages
        before = self.estimate(prompt)
        count = len(messages)
        skipped = CompactionResult("skipped", trigger, before, before, count, count)
        if not messages or (trigger == "auto" and self.circuit_open):
            return skipped
        required = trigger in ("force", "emergency")
        older, recent = _split(messages, self.thresholds.keep_recent_tokens, required)
        if not older:
            return skipped
        instruction = build_compaction_instruction(
            include_analysis=not getattr(self.client, "thinking_enabled", False),
            custom_instructions=instructions,
        )
        # Keep billing provisional until all cancellable work has finished.
        usages: list[TokenUsage] = []
        strategy: CompactionStrategy = "llm_summary"
        try:
            summary = await cancellation.wait(
                self._summarize(prompt, older, instruction, required, usages)
            )
        except RunCancelled:
            raise
        except Exception as exc:
            cancellation.check()
            if not required:
                for usage in usages:
                    self.conversation.record_usage(usage)
                self.consecutive_failures += 1
                return CompactionResult(
                    "failed",
                    trigger,
                    before,
                    before,
                    count,
                    count,
                    reason=str(exc) or type(exc).__name__,
                    usage=sum(usages, TokenUsage()),
                )
            strategy = "deterministic_trim"
            summary = self._fallback(messages, len(older))

        attachments: list[CompactAttachment] = []
        ctx = PostCompactContext(self.cwd, recent, self.thresholds)
        for provider in self.providers:
            try:
                attachments.extend(await cancellation.wait(self._collect(provider, ctx)))
            except RunCancelled:
                raise
            except Exception:
                # Optional attachments must never prevent context recovery.
                continue

        pending = messages[-1].role == "user"
        target = int(self.thresholds.auto_compact_threshold * 0.7)

        def size(history: Group) -> int:
            return estimate_prompt_tokens(prompt.system_prompt, history, prompt.tools)

        history = _assemble(summary, attachments, recent, pending)
        while attachments and size(history) > target:
            attachments.pop()
            history = _assemble(summary, attachments, recent, pending)
        if size(history) > target:
            groups = partition_atomic_groups(recent)
            while len(groups) > 1 and size(history) > target:
                recent = recent[len(groups.pop(0)) :]
                if strategy == "deterministic_trim":
                    summary = self._fallback(messages, count - len(recent))
                history = _assemble(summary, attachments, recent, pending)
            if size(history) > target:
                # Never edit a signed thinking block or rewrite tool arguments.
                # If even the last exchange cannot fit, omit the entire unit.
                budget = target - size(())
                history = self._shrink(history, budget)
                if estimate_messages_tokens(history) > budget and recent:
                    if strategy == "deterministic_trim":
                        summary = self._fallback(messages, count)
                    summary += "\n[Last exchange omitted due to extreme context size]"
                    history = _assemble(summary, (), (), pending)

        # On very small windows the summary itself can exhaust the budget.
        # Compact its body while keeping both tags and the continuation prompt.
        if size(history) > target:
            body_limit = len(summary)
            while size(history) > target and body_limit > 64:
                body_limit //= 2
                body = summary[:body_limit] + " [Truncated]"
                if strategy == "deterministic_trim":
                    body = self._fallback(messages, count, body_limit)
                history = _assemble(body, (), (), pending)

        cancellation.check()
        if on_compacted is not None:
            await on_compacted(trigger, strategy, history)
        self.conversation.replace_messages(history)
        if self._original_request is None:
            self._original_request = messages[0].text_content()[:1500]
        for usage in usages:
            self.conversation.record_usage(usage)
        self.token_tracker.reset_after_compaction(history)
        if strategy == "llm_summary":
            self.consecutive_failures = 0
        return CompactionResult(
            "completed",
            trigger,
            before,
            size(history),
            count,
            len(history),
            strategy,
            tuple(a.label for a in attachments if a.source == "recent_files"),
            usage=sum(usages, TokenUsage()),
        )

    @staticmethod
    async def _collect(
        provider: PostCompactAttachmentProvider, ctx: PostCompactContext
    ) -> Sequence[CompactAttachment]:
        return await provider.collect(ctx)

    def _fallback(self, messages: Group, omitted: int, limit: int = 1500) -> str:
        files = "\n".join(map(str, self.file_tracker.recent_paths(self.config.reinject_max_files)))
        original = (
            self._original_request
            if self._original_request is not None
            else messages[0].text_content()[:1500]
        )
        return (
            f"Original request: {original[:limit]}\n"
            f"{omitted} messages omitted.\nRecent files:\n{files[:limit]}"
        )

    @staticmethod
    def _shrink(history: Group, limit: int) -> Group:
        copy = tuple(m.model_copy(deep=True) for m in history)
        blocks = [
            b for m in copy[1:] for b in m.content if isinstance(b, (TextBlock, ToolResultBlock))
        ]
        while estimate_messages_tokens(copy) > limit:
            candidates = [
                b
                for b in blocks
                if len(b.content if isinstance(b, ToolResultBlock) else b.text) > 128
            ]
            if not candidates:
                break
            block = max(
                candidates,
                key=lambda b: len(b.content if isinstance(b, ToolResultBlock) else b.text),
            )
            notice = "\n[Truncated for context budget]"
            if isinstance(block, ToolResultBlock):
                block.content = block.content[: len(block.content) // 2] + notice
            else:
                block.text = block.text[: len(block.text) // 2] + notice
        return copy

    def _requests(
        self, prompt: AssembledPrompt, older: Group, instruction: str, force_plaintext: bool
    ) -> Iterator[tuple[AssembledPrompt, bool]]:
        limit = self.thresholds.effective_window
        if not force_plaintext:
            copied = [m.model_copy(deep=True) for m in prompt.messages]
            if copied[-1].role == "user":
                copied[-1].content.append(TextBlock(text=instruction))
            else:
                copied.append(Message.user_text(instruction))
            if estimate_prompt_tokens(prompt.system_prompt, copied, prompt.tools) <= limit:
                yield AssembledPrompt(prompt.system_prompt, tuple(copied), prompt.tools), False
        system = "You are a concise technical summarization assistant. Never invoke tools."
        groups = partition_atomic_groups(older)
        for stage in range(3):
            dropped = 0
            if stage == 2:
                if len(groups) < 2:
                    break
                dropped = sum(map(len, groups[: max(1, len(groups) // 4)]))
            while True:
                header = (
                    f"[Earliest {dropped} messages omitted due to extreme context size]\n"
                    if dropped
                    else ""
                )
                text = transcript(older[dropped:], strip_results=stage > 0)
                request = Message.user_text(header + text + "\n\n" + instruction)
                if estimate_prompt_tokens(system, [request], None) <= limit:
                    yield AssembledPrompt(system, (request,)), True
                    break
                if stage != 2:
                    break
                remaining = partition_atomic_groups(older[dropped:])
                if len(remaining) <= 1:
                    return
                dropped += sum(map(len, remaining[: max(1, len(remaining) // 2)]))

    async def _summarize(
        self,
        prompt: AssembledPrompt,
        older: Group,
        instruction: str,
        force_plaintext: bool,
        usages: list[TokenUsage],
    ) -> str:
        for request, plaintext in self._requests(prompt, older, instruction, force_plaintext):
            stream = self.client.stream_chat(
                system_prompt=request.system_prompt,
                messages=request.messages,
                tools=request.tools,
                max_tokens=self.thresholds.summary_reserve,
                model=self._model_override,
            )
            text = []
            invalid = False
            usage = TokenUsage()
            try:
                async for event in stream:
                    if isinstance(event, UsageEvent):
                        usage = event.usage
                    elif isinstance(event, TextDeltaEvent):
                        text.append(event.delta)
                    elif isinstance(event, ToolUseEvent):
                        invalid = True
                    elif isinstance(event, ErrorEvent):
                        usages.append(usage)
                        if event.error_code != "prompt_too_long":
                            raise _SummaryError(event.message)
                        break
                    elif isinstance(event, MessageDoneEvent):
                        usages.append(usage)
                        if not invalid and (summary := extract_summary("".join(text))):
                            return summary
                        if plaintext:
                            raise _SummaryError("Invalid plaintext summary.")
                        break
                else:
                    raise _SummaryError("Incomplete summary stream.")
            finally:
                if close := getattr(stream, "aclose", None):
                    await close()
        raise _SummaryError("Cannot fit the compaction request in the context window.")
