"""Widgets for chat input, the transcript, and session status."""

import json
from collections.abc import Sequence
from typing import Any, Literal

from rich.cells import cell_len
from rich.text import Text
from textual.app import RenderResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.geometry import Size
from textual.message import Message as TextualMessage
from textual.widgets import Static, TextArea

from treejcode.config import AgentMode
from treejcode.session.models import (
    ContentBlock,
    TextBlock,
    ThinkingBlock,
    TokenUsage,
    ToolResultBlock,
    ToolUseBlock,
)

type ChatState = str


def _preview(value: str, limit: int = 200) -> str:
    text = " ".join(value.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _tool_label(name: str, params: dict[str, Any]) -> str:
    args = ", ".join(
        f"{key}={json.dumps(value, ensure_ascii=False, default=str)}"
        for key, value in params.items()
    )
    return f"{name}({_preview(args, limit=100)})"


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
        if blocks and isinstance(blocks[0], ToolResultBlock):
            title = "Tool results"
        content = Text(title, style="bold")
        for block in blocks:
            if isinstance(block, ThinkingBlock) and block.thinking:
                content.append("\nThinking\n", style="dim italic")
                content.append(block.thinking, style="dim italic")
            elif isinstance(block, TextBlock) and block.text:
                content.append("\n")
                content.append(block.text)
            elif isinstance(block, ToolUseBlock):
                content.append(f"\n⚙ {_tool_label(block.name, block.input)}", style="dim")
            elif isinstance(block, ToolResultBlock):
                mark = "✗" if block.is_error else "✓"
                content.append(f"\n{mark} {block.tool_use_id} ", style="dim")
                content.append(_preview(block.content))
        if notice:
            content.append("\n")
            content.append(notice, style="dim" if notice == "[Cancelled]" else "bold red")
        self.update(content)


class ToolCallView(Static):
    def __init__(self) -> None:
        super().__init__(markup=False)
        self._label = ""

    def set_running(self, name: str, params: dict[str, Any]) -> None:
        self._label = _tool_label(name, params)
        self.update(Text(f"⚙ {self._label} ...", style="dim"))

    def set_result(self, content: str, is_error: bool, duration_ms: int) -> None:
        mark = "✗" if is_error else "✓"
        text = Text(f"{mark} {self._label} ({duration_ms}ms)", style="red" if is_error else "green")
        if preview := _preview(content):
            text.append(f"\n{preview}", style="dim")
        self.update(text)

    def set_interrupted(self, notice: str) -> None:
        self.update(Text(f"✗ {self._label} {notice}", style="dim"))


class StatusBar(Static):
    def __init__(
        self, provider: str, model: str, usage: TokenUsage, *, mode: AgentMode = "default"
    ) -> None:
        super().__init__(markup=False)
        self._provider = provider
        self._identity = f"{provider} / {model}"
        self.set_status(usage, "Idle", mode=mode)

    def set_status(self, usage: TokenUsage, state: ChatState, *, mode: AgentMode) -> None:
        self._mode_label = f"Mode: {mode.title()}"
        self._tokens = (
            f"Tokens: {usage.input_tokens} in / {usage.output_tokens} out "
            f"(Total: {usage.total_tokens})"
        )
        self._state = f"State: {state}"
        self.update(self._status_text(0))

    def _status_text(self, width: int) -> Text:
        details = f" | {self._tokens} | {self._state}"
        mode = f" | {self._mode_label}"
        if width and width < cell_len(self._provider + mode + details):
            identity_width = width - cell_len(details)
            if identity_width <= 0:
                return Text(f"{self._identity}\n{self._mode_label}\n{self._tokens}\n{self._state}")
            identity = Text(self._identity)
            identity.truncate(identity_width, overflow="ellipsis")
            return identity.append(details + "\n" + self._mode_label)
        identity = Text(self._identity)
        if width:
            identity.truncate(width - cell_len(mode + details), overflow="ellipsis")
        return identity.append(mode + details)

    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        return self._status_text(width).plain.count("\n") + 1

    def render(self) -> RenderResult:
        return self._status_text(self.content_size.width)
