"""Flat tool schemas with identity bound at registration, never in model input."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from treejcode.tools import BaseTool, Tool, ToolContext, ToolResult

from .models import TeamError

if TYPE_CHECKING:
    from .manager import TeamManager


def team_tools(
    manager: TeamManager, caller: str, context: Callable[[], dict[str, Any]] = dict
) -> tuple[Tool, ...]:
    text = {"type": "string"}
    flag = {"type": "boolean"}
    ids = {"type": "array", "items": text}
    status = {"type": "string", "enum": ["pending", "in_progress", "completed", "cancelled"]}
    tools = []

    def add(tool_name: str, help_text: str, required: list[str], **fields: Any) -> None:
        name, description = tool_name, help_text

        async def invoke(params: dict[str, Any], ctx: ToolContext) -> ToolResult:
            try:
                for key, value in params.items():
                    if fields[key] is ids and any(not isinstance(i, str) for i in value):
                        raise TeamError(f"{key} requires task IDs")
                result = await _execute(manager, caller, name, params, context())
                if isinstance(result, str):
                    return ToolResult(content=result)
                return ToolResult(
                    content=json.dumps(result, ensure_ascii=False, default=str), metadata=result
                )
            except TeamError as exc:
                return ToolResult(content=str(exc), is_error=True)

        tools.append(
            BaseTool(
                name,
                description,
                {
                    "type": "object",
                    "properties": fields,
                    "required": required,
                    "additionalProperties": False,
                },
                "read",
                invoke,
                is_concurrency_safe=name == "TaskList",
            )
        )

    if caller == "lead":
        add(
            "TeamCreate",
            "Create one team for parallel work.",
            ["name"],
            name=text,
            description=text,
        )
        add("TeamDelete", "Disband team. Force stops busy members.", [], force=flag)
        add(
            "TeamSpawn",
            "Start a persistent teammate. Optionally isolate in a worktree.",
            ["name", "prompt"],
            name=text,
            prompt=text,
            subagent_type=text,
            model=text,
            isolation={"type": "string", "enum": ["worktree"]},
            max_turns={"type": "integer", "minimum": 1},
            permission_mode={"type": "string", "enum": ["dontAsk", "plan"]},
        )
        add("TeamStop", "Stop teammate and release tasks.", ["name"], name=text)
        add(
            "TeamWait",
            "Wait for updates, optionally from a named teammate.",
            [],
            target=text,
            timeout_seconds={"type": "number", "minimum": 0.1, "maximum": 300},
        )
    add(
        "TaskCreate",
        "Add a shared task.",
        ["title"],
        title=text,
        description=text,
        blocked_by=ids,
        owner=text,
    )
    add(
        "TaskUpdate",
        "Change a task or claim a ready task with claim=true.",
        ["task_id"],
        task_id=text,
        status=status,
        owner={"type": ["string", "null"]},
        claim=flag,
        add_blocked_by=ids,
        remove_blocked_by=ids,
        result_summary=text,
    )
    add(
        "TaskList",
        "List tasks or inspect one task by task_id.",
        [],
        status=status,
        owner=text,
        task_id=text,
    )
    add(
        "SendMessage",
        "Send to lead or a named peer. Only lead can broadcast to *.",
        ["to", "message"],
        to=text,
        message=text,
    )
    return tuple(tools)


async def _execute(
    m: TeamManager, caller: str, name: str, p: dict[str, Any], context: dict[str, Any]
) -> dict[str, Any] | str:
    if name == "TeamCreate":
        return asdict(await m.create_team(**p))
    m.require_team()
    if name == "TeamDelete":
        return await m.delete_team(**p)
    if name == "TeamSpawn":
        inherited = {
            k: context[k] for k in ("parent_mode", "parent_tools", "parent_cwd") if k in context
        }
        return asdict(await m.spawn(**p, **inherited))
    if name == "TeamStop":
        return await m.stop(**p)
    if name == "TeamWait":
        return asdict(await m.wait(**p, cancel_event=context.get("cancel_event")))
    if name == "SendMessage":
        await m.send_message(caller, **p)
        return "Message sent"
    owners = frozenset({"lead", *(member.name for member in m.members)})
    if name == "TaskCreate":
        return asdict(await m.board.create_task(**p, valid_owners=owners))
    if name == "TaskUpdate":
        if p.get("owner") is not None and p["owner"] not in owners:
            raise TeamError("Unknown owner")
        return asdict(await m.board.update_task(**p, caller=caller))
    if "task_id" in p:
        return asdict(m.board.get_task(p["task_id"]))
    return {
        "tasks": [
            dict(
                id=t.id,
                title=t.title,
                owner=t.owner,
                status=t.status,
                blocked_by=t.blocked_by,
                ready=m.board.is_ready(t),
            )
            for t in m.board.list_tasks(**p)
        ]
    }
