"""Widgets for chat input, the transcript, and session status."""

from collections.abc import Sequence
from typing import Literal

from rich.cells import cell_len
from rich.text import Text
from textual.app import RenderResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.message import Message as TextualMessage
from textual.widgets import Static, TextArea

from treejcode.session.models import ContentBlock, TextBlock, ThinkingBlock, TokenUsage

type ChatState = Literal["Idle", "Thinking...", "Streaming..."]


class ChatInput(TextArea):
    BINDINGS = [
        Binding("enter", "submit", show=False, priority=True),
        Binding("shift+enter,ctrl+j", "chat_newline", show=False, priority=True),
    ]

    class Submitted(TextualMessage):
        def __init__(self, text: str) -> None:
            super().__init__()
            self.text = text

    def action_submit(self) -> None:
        if not self.read_only and self.text.strip():
            text = self.text
            self.clear()
            self.post_message(self.Submitted(text))

    def action_chat_newline(self) -> None:
        if not self.read_only:
            self.replace("\n", *self.selection, maintain_selection_offset=False)


class ConversationView(VerticalScroll):
    def follow_latest(self) -> None:
        self.scroll_end(animate=False, x_axis=False)


class MessageView(Static):
    def __init__(
        self, role: Literal["user", "assistant"], blocks: Sequence[ContentBlock] = ()
    ) -> None:
        super().__init__(markup=False)
        self._role = role
        self.set_content(blocks)

    def set_content(self, blocks: Sequence[ContentBlock], notice: str = "") -> None:
        title = "You" if self._role == "user" else "Assistant"
        content = Text(title, style="bold")
        for block in blocks:
            if isinstance(block, ThinkingBlock) and block.thinking:
                content.append("\nThinking\n", style="dim italic")
                content.append(block.thinking, style="dim italic")
            elif isinstance(block, TextBlock) and block.text:
                content.append("\n")
                content.append(block.text)
        if notice:
            content.append("\n")
            content.append(notice, style="dim" if notice == "[Cancelled]" else "bold red")
        self.update(content)


class StatusBar(Static):
    def __init__(self, provider: str, model: str, usage: TokenUsage) -> None:
        super().__init__(markup=False)
        self._identity = f"{provider} / {model}"
        self.set_status(usage, "Idle")

    def set_status(self, usage: TokenUsage, state: ChatState) -> None:
        self._details = (
            f" | Tokens: {usage.input_tokens} in / {usage.output_tokens} out "
            f"(Total: {usage.total_tokens}) | State: {state}"
        )
        self.update(f"{self._identity}{self._details}", layout=False)

    def render(self) -> RenderResult:
        identity_width = self.content_size.width - cell_len(self._details)
        if 0 < identity_width < cell_len(self._identity):
            content = Text(self._identity)
            content.truncate(identity_width, overflow="ellipsis")
            content.append(self._details)
            return content
        return super().render()
