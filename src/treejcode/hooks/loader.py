"""Read, validate and merge hook files in a worker thread."""

import math
import re
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

from treejcode.config import HookConfig
from treejcode.security.models import SecurityConfig
from treejcode.security.path_sandbox import config_roots

from .conditions import parse_condition
from .models import (
    VALID_HOOK_EVENTS,
    AgentAction,
    CommandAction,
    HookAction,
    HookDefinition,
    HookLoadResult,
    HookLoadWarning,
    HookSource,
    HttpAction,
    PromptAction,
)


def _flag(data: dict, key: str, default: bool = False) -> bool:
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be a boolean.")
    return value


def _text(data: dict, key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty string.")
    return value


def validate_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Hook URL must use http:// or https:// with a host.")


def _action(item: dict) -> HookAction:
    data = item.get("action")
    if not isinstance(data, dict):
        raise ValueError("action must be a mapping.")
    kind = _text(data, "type")

    def flag(key: str) -> bool:
        root = _flag(item, key)
        value = _flag(data, key, root)
        if key in item and value != root:
            raise ValueError(f"Conflicting values for {key}.")
        return value

    reject = flag("reject")
    dynamic = flag("reject_on_nonzero")
    if reject and dynamic:
        raise ValueError(
            "Cannot combine reject: true and reject_on_nonzero: true on the same hook."
        )
    if reject and item["event"] != "pre_tool_use":
        raise ValueError("reject: true is only allowed on pre_tool_use hooks.")
    if dynamic and (item["event"] != "pre_tool_use" or kind != "command"):
        raise ValueError("reject_on_nonzero: true is only allowed on pre_tool_use command hooks.")

    timeout = data.get("timeout")
    if "timeout" in data and (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise ValueError("timeout must be a positive finite number.")
    if kind == "command":
        return CommandAction(_text(data, "command"), timeout, reject, dynamic)
    if kind in ("prompt", "agent"):
        if "prompt" in data and "message" in data:
            raise ValueError("Specify only one of prompt and message.")
        prompt = _text(data, "message" if "message" in data else "prompt")
        if kind == "prompt":
            return PromptAction(prompt, reject)
        return AgentAction(prompt, timeout, reject)
    if kind != "http":
        raise ValueError("Unknown hook action type.")

    url = _text(data, "url")
    validate_url(url)
    method = _text(data, "method").upper() if "method" in data else "POST"
    if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        raise ValueError("Unsupported HTTP method.")
    headers = data.get("headers", {})
    if not isinstance(headers, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in headers.items()
    ):
        raise ValueError("headers must map strings to strings.")
    body = data.get("body")
    if body is not None and not isinstance(body, (str, dict, list)):
        raise ValueError("body must be a string, mapping or list.")
    return HttpAction(url, method, tuple(headers.items()), body, timeout, reject)


def _parse(item: dict, source: HookSource, path: Path, index: int) -> HookDefinition:
    hook_id = item.get("id", f"{source}:{index}")
    if not isinstance(hook_id, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}", hook_id
    ):
        raise ValueError("Invalid hook id.")
    if "name" in item and not isinstance(item["name"], str):
        raise ValueError("name must be a string.")
    event = _text(item, "event")
    if event not in VALID_HOOK_EVENTS:
        raise ValueError(f"Unknown hook event '{event}'.")
    asynchronous = _flag(item, "async")
    if asynchronous and event == "pre_tool_use":
        raise ValueError("async: true is not allowed on pre_tool_use hooks.")
    expr = item.get("if")
    condition = parse_condition(expr)
    return HookDefinition(
        id=hook_id,
        explicit_id="id" in item,
        event=event,
        name=item.get("name"),
        source=source,
        source_path=path,
        action=_action(item),
        condition=condition,
        raw_condition=str(expr).lower() if isinstance(expr, bool) else expr,
        enabled=_flag(item, "enabled", True),
        once=_flag(item, "once"),
        is_async=asynchronous,
    )


def _read(path: Path) -> list[Any]:
    root = yaml.safe_load(path.read_text(encoding="utf-8"))
    if root is None:
        return []
    if not isinstance(root, dict):
        raise ValueError("Expected a YAML mapping.")
    entries = root.get("hooks")
    if entries is None:
        return []
    if not isinstance(entries, list):
        raise ValueError("hooks must be a list.")
    return entries


def load_hooks(
    cwd: Path, security_config: SecurityConfig, hook_config: HookConfig
) -> HookLoadResult:
    project, global_dir = config_roots(cwd, security_config)
    files: list[tuple[HookSource, Path]] = [("global", global_dir / "config.yaml")]
    if hook_config.allow_project_hooks:
        files.extend(
            [("project", project / "config.yaml"), ("local", project / "config.local.yaml")]
        )
    hooks: list[HookDefinition] = []
    warnings: list[HookLoadWarning] = []
    positions: dict[str, int] = {}
    for source, path in files:
        try:
            items = _read(path)
        except FileNotFoundError:
            continue
        except (OSError, yaml.YAMLError, ValueError, RecursionError, OverflowError) as exc:
            warnings.append(HookLoadWarning(path, source, str(exc)))
            continue
        for index, item in enumerate(items):
            hook_id = item.get("id") if isinstance(item, dict) else None
            try:
                if not isinstance(item, dict):
                    raise ValueError("Expected a hook mapping.")
                hook = _parse(item, source, path, index)
            except (ValueError, OverflowError) as exc:
                label = hook_id if isinstance(hook_id, str) else f"{source}:{index}"
                warnings.append(HookLoadWarning(path, source, str(exc), label))
                continue
            if hook.explicit_id and hook.id in positions:
                pos = positions[hook.id]
                prev = hooks[pos]
                if prev.source == source:
                    warnings.append(HookLoadWarning(path, source, "Duplicate hook id.", hook.id))
                hooks[pos] = replace(hook, overridden_from=(*prev.overridden_from, prev.source))
            else:
                if hook.explicit_id:
                    positions[hook.id] = len(hooks)
                hooks.append(hook)
    for hook in hooks:
        if not hook.explicit_id and hook.id in positions:
            warnings.append(
                HookLoadWarning(
                    hook.source_path,
                    hook.source,
                    "Generated id also used by an explicit hook.",
                    hook.id,
                )
            )
    return HookLoadResult(tuple(hooks), tuple(warnings))
