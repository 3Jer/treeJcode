"""Expand only placeholders present in the original template."""

from __future__ import annotations

import json
import os
import re
import shlex
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from .models import HookContext

type EscapeMode = Literal["raw", "shell", "json_string", "header"]
_VAR_PATTERN = re.compile(
    r"\$(?:TOOL_ARGS\.([A-Za-z_][A-Za-z0-9_.-]*)"
    r"|(EVENT|TOOL_NAME|FILE_PATH|ARGS_JSON|TOOL_RESULT|MESSAGE|ERROR|CWD|SESSION_ID)\b)"
)


def extract_file_path(tool_name: str, tool_args: Mapping[str, Any]) -> str:
    for key in ("path", "file_path", "filepath"):
        value = tool_args.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def _resolve(name: str, ctx: HookContext) -> str:
    if name == "ARGS_JSON":
        return json.dumps(ctx.tool_args, ensure_ascii=False, sort_keys=True)
    if name == "FILE_PATH":
        return ctx.get_field("file_path")
    return str(getattr(ctx, name.lower()))


def expand_template(template: str, ctx: HookContext, *, escape: EscapeMode = "raw") -> str:
    quote = ""
    previous = 0

    def substitute(match: re.Match[str]) -> str:
        nonlocal quote, previous
        key, name = match.groups()
        value = ctx.get_field(f"args.{key}") if key else _resolve(name, ctx)
        if escape == "shell":
            # Close any surrounding literal, insert one shell-quoted word, then
            # reopen the literal. Inspect the template only, never user data.
            escaped = False
            for char in template[previous : match.start()]:
                if escaped:
                    escaped = False
                elif char == "\\" and quote != "'":
                    escaped = True
                elif char == quote:
                    quote = ""
                elif not quote and char in ("'", '"'):
                    quote = char
            previous = match.end()
            if escaped:
                raise ValueError("Use TREEJCODE_HOOK_* for escaped shell placeholders.")
            return quote + shlex.quote(value) + quote
        if escape == "json_string":
            return json.dumps(value, ensure_ascii=False)[1:-1]
        return value

    result = _VAR_PATTERN.sub(substitute, template)
    return result.replace("\r", "").replace("\n", "") if escape == "header" else result


def build_hook_env(ctx: HookContext) -> dict[str, str]:
    env = os.environ.copy()
    for name in (
        "EVENT",
        "TOOL_NAME",
        "FILE_PATH",
        "ARGS_JSON",
        "TOOL_RESULT",
        "MESSAGE",
        "ERROR",
        "CWD",
        "SESSION_ID",
        "MODE",
    ):
        value = _resolve(name, ctx)
        if name == "TOOL_RESULT":
            value = value.encode()[:16384].decode(errors="ignore")
        env[f"TREEJCODE_HOOK_{name}"] = value
    return env
