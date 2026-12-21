"""Tool middleware for serialized approvals and in-session rule learning."""

import asyncio
import json
from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

from treejcode.security.engine import PermissionEngine
from treejcode.security.models import (
    ApprovalChoice,
    ApprovalHandler,
    PermissionDecision,
    PermissionMode,
    PermissionRequest,
)
from treejcode.security.path_sandbox import SEARCH_TOOLS
from treejcode.security.rules import PermissionConfigError
from treejcode.tools.base import Tool, ToolContext, ToolNext, ToolResult


def _denied(content: str, *, layer: str, reason: str) -> ToolResult:
    return ToolResult(
        content=content,
        is_error=True,
        metadata={
            "blocked_by_security": True,
            "security_layer": layer,
            "security_reason": reason,
        },
    )


class PermissionMiddleware:
    """Run the tool only after policy evaluation and any required human approval."""

    def __init__(
        self,
        engine: PermissionEngine,
        *,
        get_mode: Callable[[], PermissionMode] = lambda: "default",
        sandbox_auto_allow: Callable[[], bool] = lambda: False,
        approval_handler: ApprovalHandler | None = None,
        approval_lock: asyncio.Lock | None = None,
    ) -> None:
        self._engine = engine
        self._get_mode = get_mode
        self._sandbox_auto_allow = sandbox_auto_allow
        self._approval_handler = approval_handler
        self._approval_lock = approval_lock or asyncio.Lock()

    @property
    def engine(self) -> PermissionEngine:
        return self._engine

    async def __call__(
        self,
        tool: Tool,
        params: dict[str, Any],
        ctx: ToolContext,
        call_next: ToolNext,
        *,
        tool_use_id: str = "",
        approval_handler: ApprovalHandler | None = None,
    ) -> ToolResult:
        decision = await self._evaluate(tool, params, ctx)
        if decision.action == "ask":
            async with self._approval_lock:
                decision = await self._evaluate(tool, params, ctx)
                if decision.action == "ask":
                    handler = self._approval_handler or approval_handler
                    if handler is None:
                        return _denied(
                            f"Permission denied: {decision.reason} "
                            "(no interactive approval handler available)",
                            layer=decision.layer,
                            reason=decision.reason,
                        )
                    request = PermissionRequest(
                        request_id=uuid4().hex,
                        tool_use_id=tool_use_id,
                        tool_name=tool.name,
                        params=deepcopy(params),
                        summary=_summarize(tool.name, params),
                        reason=decision.reason,
                        layer=decision.layer,
                        suggested_rule=decision.suggested_rule,
                        out_of_sandbox=decision.out_of_sandbox,
                    )
                    choice = await handler.request_approval(request)
                    if choice != "deny" and decision.rewritten_params is not None:
                        current = await self._evaluate(tool, params, ctx)
                        if (
                            current.action == "deny"
                            or current.rewritten_params != decision.rewritten_params
                            or current.out_of_sandbox != decision.out_of_sandbox
                        ):
                            return _denied(
                                "Permission denied: file target changed during approval.",
                                layer="toctou",
                                reason="file target changed during approval",
                            )
                    error = await self._apply_choice(choice, decision)
                    if error is not None:
                        return error
        if decision.action == "deny":
            return _denied(
                f"Permission denied: {decision.reason}",
                layer=decision.layer,
                reason=decision.reason,
            )
        effective = decision.rewritten_params if decision.rewritten_params is not None else params
        if (
            tool.name in SEARCH_TOOLS
            and decision.rewritten_params is not None
            and self._get_mode() != "bypassPermissions"
        ):
            ctx = replace(ctx, search_root=Path(effective["path"]))
        return await call_next(tool, effective, ctx)

    async def _evaluate(
        self, tool: Tool, params: dict[str, Any], ctx: ToolContext
    ) -> PermissionDecision:
        return await asyncio.to_thread(
            self._engine.evaluate,
            tool,
            params,
            ctx,
            self._get_mode(),
            sandbox_auto_allow_active=self._sandbox_auto_allow(),
        )

    async def _apply_choice(
        self, choice: ApprovalChoice, decision: PermissionDecision
    ) -> ToolResult | None:
        if choice not in ("allow_once", "allow_always"):
            return _denied(
                f"Permission denied by user: {decision.reason}",
                layer=decision.layer,
                reason=decision.reason,
            )
        if choice == "allow_always" and decision.suggested_rule is not None:
            save = asyncio.create_task(
                asyncio.to_thread(self._engine.store.add_local_allow, decision.suggested_rule)
            )
            try:
                await asyncio.shield(save)
            except asyncio.CancelledError:
                # A running thread can still publish the rule. Keep the approval lock
                # until the update is finished before another call reads the store.
                await asyncio.gather(save, return_exceptions=True)
                raise
            except (OSError, PermissionConfigError) as exc:
                return ToolResult(content=f"Could not save permission rule: {exc}", is_error=True)
        return None


def _summarize(name: str, params: dict[str, Any]) -> str:
    for key in ("command", "path"):
        if key in params:
            return str(params[key])
    if not params:
        return name
    preview = " ".join(json.dumps(params, ensure_ascii=False).splitlines())
    summary = f"{name}({preview})"
    return summary if len(summary) <= 120 else f"{summary[:118]}…)"
