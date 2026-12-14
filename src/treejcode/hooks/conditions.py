"""Parse flat hook expressions once, then match against event contexts."""

import re
from dataclasses import dataclass
from typing import Literal

from .models import HookContext

type ConditionOperator = Literal["==", "!=", "=~", "!~", "glob"]
type LogicalCombinator = Literal["and", "or"]


class ConditionParseError(ValueError):
    """Invalid hook condition."""


@dataclass(frozen=True, slots=True)
class SingleCondition:
    field: str
    operator: ConditionOperator
    value: str
    compiled_regex: re.Pattern[str] | None = None
    compiled_glob: re.Pattern[str] | None = None


@dataclass(frozen=True, slots=True)
class ConditionGroup:
    combinator: LogicalCombinator = "and"
    conditions: tuple[SingleCondition, ...] = ()
    constant: bool | None = None


def compile_glob_pattern(pattern: str, *, case_insensitive: bool = False) -> re.Pattern[str]:
    parts = []
    for match in re.finditer(r"/\*\*$|\*\*/|\*\*|.", pattern.replace("\\", "/"), re.S):
        token = match[0]
        parts.append(
            {"/**": r"(?:/.*)?", "**/": r"(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}.get(
                token, re.escape(token)
            )
        )
    return re.compile("".join(parts), re.I if case_insensitive else 0)


def match_glob(pattern: str, value: str, *, case_insensitive: bool = False) -> bool:
    regex = compile_glob_pattern(pattern, case_insensitive=case_insensitive)
    return bool(regex.fullmatch(value.replace("\\", "/")))


_CLAUSE = re.compile(r"\s*([a-zA-Z_][a-zA-Z0-9_.]*)\s*(==|!=|=~|!~|\bglob\b)\s*")
_BARE = re.compile(r"""(?:(?!&&|\|\|)[^\s()'"])+""")


def _literal(expr: str, start: int, regex: bool) -> tuple[str, bool, int]:
    quote = expr[start : start + 1]
    if quote not in ('"', "'", "/"):
        match = _BARE.match(expr, start)
        if not match:
            raise ConditionParseError("Expected a value without grouping parentheses.")
        return match[0], False, match.end()
    if quote == "/" and not regex:
        raise ConditionParseError("Slash literals require =~ or !~. Quote paths.")
    escapes = {"/": "/"} if quote == "/" else {'"': '"', "'": "'", "\\": "\\", "n": "\n", "t": "\t"}
    value = []
    i = start + 1
    while i < len(expr):
        char = expr[i]
        i += 1
        if char == quote:
            ignore_case = quote == "/" and expr.startswith("i", i)
            return "".join(value), ignore_case, i + int(ignore_case)
        if char == "\\" and i < len(expr):
            char = escapes.get(expr[i], "\\" + expr[i])
            i += 1
        value.append(char)
    raise ConditionParseError("Unclosed quoted value or regex.")


def parse_condition(expr: str | bool | None) -> ConditionGroup | None:
    if expr is None or isinstance(expr, str) and not expr.strip():
        return None
    if isinstance(expr, bool):
        return ConditionGroup(constant=expr)
    if not isinstance(expr, str):
        raise ConditionParseError("Expected a boolean or string condition.")
    expr = expr.strip()
    if expr.lower() in ("true", "false"):
        return ConditionGroup(constant=expr.lower() == "true")

    conditions = []
    join = None
    pos = 0
    while True:
        clause = _CLAUSE.match(expr, pos)
        if not clause:
            raise ConditionParseError(
                "Expected field, operator and value. Split groups into separate hooks."
            )
        field, op = clause.groups()
        regex = op in ("=~", "!~")
        value, ignore_case, pos = _literal(expr, clause.end(), regex)
        flags = re.I if field == "tool" or ignore_case else 0
        try:
            compiled = re.compile(value, flags) if regex else None
        except (re.error, OverflowError, RecursionError) as exc:
            raise ConditionParseError(f"Invalid regex: {exc}") from exc
        glob = (
            compile_glob_pattern(value, case_insensitive=field == "tool") if op == "glob" else None
        )
        conditions.append(SingleCondition(field, op, value, compiled, glob))
        while pos < len(expr) and expr[pos].isspace():
            pos += 1
        if pos == len(expr):
            break
        token = expr[pos : pos + 2]
        if token not in ("&&", "||"):
            raise ConditionParseError("Expected && or ||. Split groups into separate hooks.")
        if join and join != token:
            raise ConditionParseError(
                "Cannot mix '&&' and '||' in a single condition; split into separate hooks."
            )
        join = token
        pos += 2
    return ConditionGroup("or" if join == "||" else "and", tuple(conditions))


def _matches(cond: SingleCondition, ctx: HookContext) -> bool:
    actual = ctx.get_field(cond.field)
    if cond.compiled_glob:
        return bool(cond.compiled_glob.fullmatch(actual.replace("\\", "/")))
    if cond.compiled_regex:
        match = bool(cond.compiled_regex.search(actual))
        return match if cond.operator == "=~" else not match
    value = cond.value
    if cond.field == "tool":
        actual, value = actual.casefold(), value.casefold()
    return actual == value if cond.operator == "==" else actual != value


def evaluate_condition(group: ConditionGroup | None, ctx: HookContext) -> bool:
    if group is None:
        return True
    if group.constant is not None:
        return group.constant
    combine = all if group.combinator == "and" else any
    return combine(_matches(cond, ctx) for cond in group.conditions)
