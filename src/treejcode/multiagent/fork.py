"""Preserve the shared request prefix for sibling forks."""

from collections.abc import Sequence

from treejcode.session.models import Message, TextBlock, ToolResultBlock

FORK_BOILERPLATE_TAG = "fork_boilerplate"
FORK_PLACEHOLDER_RESULT = "Forked subagent started — executing delegated task in isolated context."


def render_fork_boilerplate(task_prompt: str) -> str:
    return f"""<fork_boilerplate>
You are a forked subagent assisting the parent agent. You are NOT the main agent.

Non-negotiable rules:
1. Do NOT fork or spawn another forked subagent.
2. Do NOT converse with the user, ask clarifying questions, or wait for confirmation.
3. Use tools directly to inspect code, gather evidence, or execute your assigned task.
4. Stay strictly within the scope of your assigned task.
5. Keep your final report under 500 words and start with "Scope:".
</fork_boilerplate>

Delegated task:
{task_prompt}"""


def build_forked_messages(
    snapshot_messages: Sequence[Message], task_prompt: str
) -> tuple[Message, ...]:
    prefix = tuple(m.model_copy(deep=True) for m in snapshot_messages)
    calls = prefix[-1].tool_uses() if prefix and prefix[-1].role == "assistant" else []
    results = [
        ToolResultBlock(tool_use_id=call.id, content=FORK_PLACEHOLDER_RESULT) for call in calls
    ]
    return (
        *prefix,
        Message(
            role="user", content=[*results, TextBlock(text=render_fork_boilerplate(task_prompt))]
        ),
    )


def has_fork_boilerplate(messages: Sequence[Message]) -> bool:
    return any(
        isinstance(block, TextBlock) and f"<{FORK_BOILERPLATE_TAG}>" in block.text.lower()
        for message in messages
        for block in message.content
    )
