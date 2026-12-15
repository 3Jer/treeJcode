"""Widgets for chat input, the transcript, and session status."""

import json
from collections.abc import Sequence
from typing import Any, Literal

from rich.cells import cell_len
from rich.text import Text
from textual.app import ComposeResult, RenderResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.geometry import Size
from textual.message import Message as TextualMessage
from textual.widgets import Static, TextArea

from treejcode.commands import CompletionCandidate
from treejcode.config import AgentMode
from treejcode.core.events import PermissionRequestEvent
from treejcode.security.models import ApprovalChoice, SandboxMode
from treejcode.session.models import (
    ContentBlock,
    TextBlock,
    ThinkingBlock,
    TokenUsage,
    ToolResultBlock,
    ToolUseBlock,
)

type ChatState = str

_MODE_LABELS = {
    "default": "Default",
    "acceptEdits": "AcceptEdits",
    "plan": "Plan",
    "bypassPermissions": "Bypass",
}
SANDBOX_LABELS = {"auto_allow": "Auto", "enabled": "On", "off": "Off"}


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
        Binding("tab", "complete_command", show=False, priority=True),
        Binding("enter", "submit", show=False, priority=True),
        Binding("shift+enter,ctrl+j", "chat_newline", show=False, priority=True),
    ]

    class CompleteRequested(TextualMessage):
        def __init__(self, prefix: str) -> None:
            super().__init__()
            self.prefix = prefix

    def slash_prefix(self) -> str | None:
        text = self.text
        if self.read_only or not text.startswith("/") or "/" in text[1:]:
            return None
        if any(char.isspace() for char in text):
            return None
        return text[1:]

    def action_complete_command(self) -> None:
        prefix = self.slash_prefix()
        if prefix is not None:
            self.post_message(self.CompleteRequested(prefix))
        elif not self.read_only:
            self.replace("\t", *self.selection, maintain_selection_offset=False)

    def set_input_text(self, text: str) -> None:
        self.text = text
        self.move_cursor((0, len(text)))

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


class CommandSuggestions(Static):
    DEFAULT_CSS = "CommandSuggestions { height: auto; padding: 0 1; background: $panel; }"

    def __init__(self) -> None:
        super().__init__(markup=False)
        self.display = False

    def show_candidates(self, candidates: Sequence[CompletionCandidate]) -> None:
        rows = []
        for item in candidates[:10]:
            alternatives = (item.command_name,) if item.is_alias else item.aliases
            aliases = ", ".join(f"/{name}" for name in alternatives)
            hint = f" ({aliases})" if aliases else ""
            rows.append(f"{item.insert_text}{hint} — {item.description}")
        if len(candidates) > 10:
            rows.append(f"… 另有 {len(candidates) - 10} 项")
        self.update("\n".join(rows))
        self.display = bool(rows)

    def clear_candidates(self) -> None:
        self.update("")
        self.display = False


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

    def set_content(
        self, blocks: Sequence[ContentBlock], notice: str = "", *, notice_style: str | None = None
    ) -> None:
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
            content.append(
                notice, style=notice_style or ("dim" if notice == "[Cancelled]" else "bold red")
            )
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


class PermissionPromptView(VerticalScroll, can_focus=True):
    BINDINGS = [
        Binding("y", "decide('allow_once')", show=False),
        Binding("n", "decide('deny')", show=False),
        Binding("a", "decide('allow_always')", show=False),
    ]

    class Decided(TextualMessage):
        def __init__(self, prompt: "PermissionPromptView", choice: ApprovalChoice) -> None:
            super().__init__()
            self.prompt = prompt
            self.choice = choice

    def __init__(self, request: PermissionRequestEvent) -> None:
        super().__init__()
        self.request = request

    def compose(self) -> ComposeResult:
        request = self.request
        text = Text(request.tool_name, style="bold")
        if request.out_of_sandbox:
            text.append(" [OUT OF SANDBOX]", style="bold yellow")
        if request.params:
            text.append("\n")
            text.append(json.dumps(request.params, ensure_ascii=False, indent=2))
        elif request.summary != request.tool_name:
            text.append(f"\n{request.summary}")
        text.append(f"\n{request.reason} ({request.layer})")
        text.append("\n(y) Allow once   (n) Deny", style="bold")
        if request.suggested_rule is not None:
            text.append(f"   (a) Always allow [{request.suggested_rule}]", style="bold")
        yield Static(text, id="permission-details", markup=False)

    def action_decide(self, choice: ApprovalChoice) -> None:
        if choice != "allow_always" or self.request.suggested_rule is not None:
            self.post_message(self.Decided(self, choice))


class StatusBar(Static):
    def __init__(
        self,
        provider: str,
        model: str,
        usage: TokenUsage,
        *,
        mode: AgentMode = "default",
        sandbox: SandboxMode = "off",
    ) -> None:
        super().__init__(markup=False)
        self._provider = provider
        self._identity = f"{provider} / {model}"
        self.set_status(usage, "Idle", mode=mode, sandbox=sandbox)

    def set_status(
        self,
        usage: TokenUsage,
        state: ChatState,
        *,
        mode: AgentMode,
        sandbox: SandboxMode = "off",
        context_tokens: int = 0,
        context_window: int = 0,
        compaction_circuit_open: bool = False,
        active_worktree: str | None = None,
        team_summary: str = "",
    ) -> None:
        self._mode_label = f"Mode: {_MODE_LABELS[mode]} | Sandbox: {SANDBOX_LABELS[sandbox]}"
        self._tokens = (
            f"Tokens: {usage.input_tokens} in / {usage.output_tokens} out "
            f"(Total: {usage.total_tokens})"
        )
        if context_window > 0:
            self._mode_label += f" | Ctx: {context_tokens / context_window:.0%}"
            if compaction_circuit_open:
                self._mode_label += " [Compact paused]"
        if team_summary:
            self._mode_label += f" | {team_summary}"
        if active_worktree:
            self._mode_label += f" | WT: {active_worktree}"
        self._mode_label += " | /plan 退出" if mode == "plan" else " | /help"
        self._state = f"State: {state}"
        self.update(self._status_text(0))

    def _status_text(self, width: int) -> Text:
        details = f" | {self._tokens} | {self._state}"
        mode = f" | {self._mode_label}"
        if width and width < cell_len(self._provider + mode + details):
            mode_lines = []
            for segment in self._mode_label.split(" | "):
                if mode_lines and cell_len(mode_lines[-1] + " | " + segment) <= width:
                    mode_lines[-1] += " | " + segment
                else:
                    mode_lines.append(segment)
            label = "\n".join(mode_lines)
            identity_width = width - cell_len(details)
            if identity_width < cell_len(self._provider):
                return Text(f"{self._identity}\n{label}\n{self._tokens}\n{self._state}")
            identity = Text(self._identity)
            identity.truncate(identity_width, overflow="ellipsis")
            return identity.append(details + "\n" + label)
        identity = Text(self._identity)
        if width:
            identity.truncate(width - cell_len(mode + details), overflow="ellipsis")
        return identity.append(mode + details)

    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        return self._status_text(width).plain.count("\n") + 1

    def render(self) -> RenderResult:
        return self._status_text(self.content_size.width)
