from collections.abc import Callable
from html import escape

from treejcode.core.prompt import PromptContext, ReminderItem

from .message_bus import TeamMessageBus
from .models import TeamMessage


def format_messages(messages: tuple[TeamMessage, ...], tag: str = "team-messages") -> str:
    body = "\n".join(
        f'<team-message id="{m.id}" from="{escape(m.sender)}"'
        f' kind="{m.kind}">{escape(m.content)}</team-message>'
        for m in messages
    )
    return f"<{tag}>\n{body}\n</{tag}>"


class LeadTeamReminderProvider:
    def __init__(
        self,
        bus: Callable[[], TeamMessageBus | None],
        prefix: Callable[[], str],
        recipient: str = "lead",
    ) -> None:
        self._bus = bus
        self._prefix = prefix
        self._recipient = recipient
        self._pending: set[str] = set()

    def get_reminders(self, context: PromptContext) -> tuple[ReminderItem, ...]:
        self._pending.clear()
        if not (bus := self._bus()):
            return ()
        prefix = ReminderItem(self._prefix(), "prefix", "team")
        messages = bus.peek_unread(self._recipient)
        if not messages:
            return (prefix,)
        self._pending = {m.id for m in messages}
        return prefix, ReminderItem(format_messages(messages, "team-updates"), "suffix", "team")

    def acknowledge_injected(self) -> None:
        if self._pending and (bus := self._bus()):
            bus.acknowledge(self._recipient, self._pending)
        self._pending.clear()


class TeammateReminderProvider(LeadTeamReminderProvider):
    def __init__(self, team_name: str, member_name: str, bus: TeamMessageBus) -> None:
        role = (
            f'You are teammate "{member_name}" in team "{team_name}". Plain text responses '
            'are not visible to other members. Use SendMessage(to="lead" or a peer name) '
            "to communicate and TaskList/TaskUpdate to coordinate tasks."
        )
        super().__init__(lambda: bus, lambda: role, member_name)
