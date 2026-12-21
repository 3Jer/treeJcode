"""Tool registration, parameter validation and middleware dispatch."""

from collections.abc import Callable
from functools import partial
from types import MappingProxyType
from typing import Any

from treejcode.tools.base import Tool, ToolContext, ToolMiddleware, ToolResult

_SCHEMA_TYPES = MappingProxyType(
    {
        "string": str,
        "integer": int,
        "number": (int, float),
        "boolean": bool,
        "array": list,
        "object": dict,
        "null": type(None),
    }
)


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self._enabled: set[str] = set()
        self._middleware: list[ToolMiddleware] = []

    def scoped(self, allowed: Callable[[str], bool]) -> "ToolRegistry":
        """Share tools and middleware, isolating registrations and enabled flags."""
        view = ToolRegistry()
        for name, tool in self._tools.items():
            if allowed(name):
                view.register(tool, enabled=self.is_enabled(name))
        view._middleware = self._middleware.copy()
        return view

    def register(self, tool: Tool, *, enabled: bool = True) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Tool '{tool.name}' is already registered.")
        self._tools[tool.name] = tool
        if enabled:
            self._enabled.add(tool.name)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def enable(self, name: str) -> None:
        if name not in self._tools:
            raise KeyError(name)
        self._enabled.add(name)

    def disable(self, name: str) -> None:
        if name not in self._tools:
            raise KeyError(name)
        self._enabled.discard(name)

    def is_enabled(self, name: str) -> bool:
        return name in self._enabled

    def list_tools(self, *, enabled_only: bool = True) -> list[Tool]:
        return [
            tool for name, tool in self._tools.items() if not enabled_only or self.is_enabled(name)
        ]

    def get_schemas(self) -> list[dict[str, Any]]:
        return [tool.to_schema() for tool in self.list_tools()]

    def add_middleware(self, middleware: ToolMiddleware) -> None:
        self._middleware.append(middleware)

    def validate_call(self, name: str, params: dict[str, Any]) -> ToolResult | None:
        """Report invalid calls before external middleware asks for approval."""
        tool = self.get(name)
        if tool is None:
            return ToolResult(content=f"Unknown tool: {name}", is_error=True)
        if not self.is_enabled(name):
            return ToolResult(content=f"Tool '{name}' is currently disabled.", is_error=True)
        if isinstance(params, dict) and "_raw" in params:
            detail = params.get("_parse_error")
            error = (
                detail
                if isinstance(detail, str) and detail
                else "Tool arguments must be a valid JSON object."
            )
        else:
            error = _parameter_error(params, tool.input_schema)
        if error is not None:
            return ToolResult(
                content=f"Invalid parameters for {name}: {error}",
                is_error=True,
                metadata={"error_kind": "tool_arg_error"},
            )
        return None

    async def execute(
        self,
        name: str,
        params: dict[str, Any],
        ctx: ToolContext,
        *,
        on_execute: Callable[[], None] | None = None,
    ) -> ToolResult:
        """Notify the caller only when all middleware has passed control to the tool."""
        try:
            error = self.validate_call(name, params)
            if error is not None:
                return error
            tool = self._tools[name]

            middleware = tuple(self._middleware)

            async def invoke(
                index: int, target: Tool, arguments: dict[str, Any], context: ToolContext
            ) -> ToolResult:
                if index == len(middleware):
                    if on_execute:
                        on_execute()
                    return await target.execute(arguments, context)
                return await middleware[index](
                    target, arguments, context, partial(invoke, index + 1)
                )

            return await invoke(0, tool, params, ctx)
        except Exception as exc:
            return ToolResult(content=f"Tool '{name}' failed: {exc}", is_error=True)


def _parameter_error(params: object, schema: dict[str, Any]) -> str | None:
    if not isinstance(params, dict):
        return "expected an object."
    for key in schema.get("required", ()):
        if key not in params:
            return f"missing required parameter '{key}'."

    properties = schema.get("properties", {})
    for key, value in params.items():
        if key not in properties:
            if schema.get("additionalProperties") is False:
                return f"unexpected parameter '{key}'."
            continue
        rules = properties[key]
        if rules is False:
            return f"unexpected parameter '{key}'."
        if rules is True:
            continue
        if not isinstance(rules, dict):
            return f"invalid schema for parameter '{key}'."
        kind = rules.get("type")
        kinds = kind if isinstance(kind, list) else (kind,)
        if not any(_matches_type(value, option) for option in kinds):
            return f"'{key}' must be of type {' or '.join(map(str, kinds))}."
        if "enum" in rules and not any(
            value == option and isinstance(value, bool) == isinstance(option, bool)
            for option in rules["enum"]
        ):
            return f"'{key}' must be one of {rules['enum']}."
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "minimum" in rules and not value >= rules["minimum"]:
                return f"'{key}' must be at least {rules['minimum']}."
            if "maximum" in rules and not value <= rules["maximum"]:
                return f"'{key}' must be at most {rules['maximum']}."
    return None


def _matches_type(value: object, kind: object) -> bool:
    expected = _SCHEMA_TYPES.get(kind) if isinstance(kind, str) else None
    return expected is None or (
        isinstance(value, expected)
        and not (kind in ("integer", "number") and isinstance(value, bool))
    )
