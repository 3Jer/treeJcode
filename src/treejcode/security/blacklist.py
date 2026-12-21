"""Quote-aware shell command inspection for permission decisions."""

import re
import shlex
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import PurePosixPath

_FORK_BOMB = re.compile(r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;?\s*:")
_REMOTE_PIPE = re.compile(
    r"(?:^|[\n;&|])\s*(?:[^\s|]*/)?(?:curl|wget)\b[^\n|;&]*"
    r"\|\s*(?:[^\s|]*/)?(?:ba|z|da|k)?sh\b",
    re.IGNORECASE,
)
_DEVICE = re.compile(r"/dev/(?:sd[a-z]\d*|nvme\d+n\d+(?:p\d+)?|hd[a-z]\d*|vd[a-z]\d*)$")
_NETWORK_DEVICES = ("/dev/tcp/", "/dev/udp/")
_REDIRECT = re.compile(r"&>>?|>>|>&|>\||<&|<>|[<>]")
_NETCAT_SHELL = re.compile(
    r"(?:^|[\n;&|])[ \t]*(?:timeout[ \t]+\S+[ \t]+)?(?:[^\s;&|]*/)?(?:nc|ncat|netcat)"
    r"(?=[ \t])[^\n;&|]*?[ \t]-[ec][ \t]+(?:/bin/)?(?:ba|da|z)?sh"
    r"(?=$|[\s;&|<>])"
)
_SHELL = re.compile(r"(?:/bin/)?(?:ba|da|z)?sh(?:\s|$)")
_CREDENTIAL_COMMANDS = frozenset(
    [
        "cat",
        "head",
        "tail",
        "less",
        "more",
        "grep",
        "egrep",
        "fgrep",
        "rg",
        "awk",
        "sed",
        "base64",
        "xxd",
        "od",
        "strings",
        "curl",
        "wget",
        "nc",
        "cp",
        "mv",
        "python",
        "python3",
    ]
)
_CREDENTIAL_PATH = re.compile(
    r"""(?:^|[\s'"(=@<>:]|file://)"""
    r"""(?:/etc/g?shadow(?=$|[\s'"),;<>])|(?:/root|~|\$HOME|\$\{HOME\})/\.ssh/id_)"""
)
_MKFS = re.compile(r"mkfs(?:\.[a-z0-9_]+)?$", re.IGNORECASE)
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_UNSAFE_RM_TARGET = frozenset(("/", "/*", "*", "~", "~/", "~/*", "$HOME", "${HOME}", ".."))


@dataclass(frozen=True, slots=True)
class ShellSplitResult:
    subcommands: tuple[str, ...]
    has_command_substitution: bool
    has_redirection: bool


@dataclass(slots=True)
class _Scan:
    commands: list[str] = field(default_factory=list)
    nested: list[str] = field(default_factory=list)
    syntax: list[str] = field(default_factory=list)
    redirects: list[tuple[str, str]] = field(default_factory=list)
    substitution: bool = False
    network_device: bool = False

    def split(self) -> ShellSplitResult:
        return ShellSplitResult(
            tuple(self.commands + self.nested), self.substitution, bool(self.redirects)
        )


def split_shell_commands(command: str) -> ShellSplitResult:
    """Return top-level commands followed by commands found inside substitutions."""
    return _scan_shell(command)[0].split()


def _scan_shell(command: str, start: int = 0, end: str = "") -> tuple[_Scan, int]:
    result = _Scan()
    quote = ""
    segment = start
    i = start
    while i < len(command):
        char = command[i]
        if char == "/" and quote != "'" and command.startswith(_NETWORK_DEVICES, i):
            result.network_device = True
        if char == quote:
            quote = ""
        elif char == "\\" and quote != "'":
            result.syntax.append(" ")
            i += 2
            continue
        elif not quote and char == end:
            break
        elif char in ("'", '"') and not quote:
            quote = char
        elif quote != "'" and (char == "`" or command.startswith("$(", i)):
            offset, terminator = (1, "`") if char == "`" else (2, ")")
            nested, i = _scan_shell(command, i + offset, terminator)
            result.substitution = True
            result.network_device |= nested.network_device
            result.nested.extend(nested.commands + nested.nested)
            result.redirects.extend(nested.redirects)
            result.syntax.extend((" ", *nested.syntax, " "))
            i += 1
            continue
        elif not quote and char == "(" and end == ")":
            nested, closing = _scan_shell(command, i + 1, ")")
            result.nested.extend(nested.commands + nested.nested)
            result.redirects.extend(nested.redirects)
            result.substitution |= nested.substitution
            result.network_device |= nested.network_device
            result.syntax.extend(nested.syntax)
            i = closing + 1
            continue
        elif not quote and char == "<" and command.startswith("<<", i):
            # Here-documents and here-strings carry data, not a device filename.
            while i + 1 < len(command) and command[i + 1] == "<":
                i += 1
        elif not quote and char in "<>&" and (redirect := _REDIRECT.match(command, i)):
            # Consume the whole operator so >& and >| do not split a command.
            i = redirect.end() - 1
            result.redirects.append((redirect.group(), command[i + 1 :]))
        elif not quote and char in "&;|\n":
            if part := command[segment:i].strip():
                result.commands.append(part)
            segment = i + 1
        result.syntax.append(char if not quote and char not in ("'", '"') else " ")
        i += 1
    if part := command[segment:i].strip():
        result.commands.append(part)
    return result, i


def dangerous_command(command: str) -> str | None:
    """Return the blacklist label for a recognized dangerous command."""
    # An escaped newline is removed by the shell outside single quotes.
    command = re.sub(r"\\\r?\n", "", command)
    try:
        scan, _ = _scan_shell(command)
    except RecursionError:
        return "excessively nested shell command"
    syntax = "".join(scan.syntax)
    if _FORK_BOMB.search(syntax):
        return "fork bomb"
    if _REMOTE_PIPE.search(syntax):
        return "remote pipe to shell"
    if scan.network_device or _NETCAT_SHELL.search(syntax):
        return "reverse shell"
    for operator, redirect in scan.redirects:
        try:
            lexer = shlex.shlex(redirect, posix=True, punctuation_chars=";&|<>")
            lexer.whitespace_split = True
            target = lexer.get_token()
        except ValueError:
            continue
        if target and target.startswith(_NETWORK_DEVICES):
            return "reverse shell"
        if ">" in operator and target and _DEVICE.fullmatch(target):
            return "block device overwrite"
    # Keep arguments scoped to the command that actually consumes them.
    for part in scan.split().subcommands:
        if label := _dangerous_subcommand(part):
            return label
    return None


def _dangerous_subcommand(command: str) -> str | None:
    lexer = shlex.shlex(command, posix=True, punctuation_chars="<>&|")
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError:
        return None
    while tokens:
        word = tokens.pop(0)
        name = PurePosixPath(word.lstrip("(")).name.lower()
        if _ASSIGNMENT.match(word) or name in {"sudo", "env", "command", "exec", "then", "do", "!"}:
            continue
        break
    else:
        return None

    # Quoted command strings and shell arguments are masked in scan.syntax.
    if name in {"sh", "bash", "dash", "zsh"} and any(
        option == "-c" and re.search(r"\bbash\s+-i\b.*?/dev/(?:tcp|udp)/", script)
        for option, script in pairwise(tokens)
    ):
        return "reverse shell"
    if name in {"nc", "ncat", "netcat"} and any(
        option in {"-e", "-c"} and _SHELL.match(target) for option, target in pairwise(tokens)
    ):
        return "reverse shell"
    if name in _CREDENTIAL_COMMANDS and any(_CREDENTIAL_PATH.search(arg) for arg in tokens):
        return "sensitive system file access"
    if name == "rm":
        options = (
            [token for token in tokens[: tokens.index("--")] if token.startswith("-")]
            if "--" in tokens
            else [token for token in tokens if token.startswith("-")]
        )
        recursive = any(
            option == "--recursive"
            or (not option.startswith("--") and ("r" in option or "R" in option))
            for option in options
        )
        if recursive and any(token in _UNSAFE_RM_TARGET for token in tokens):
            return "recursive deletion of a protected target"
    if _MKFS.fullmatch(name) or name in {"shutdown", "reboot", "halt", "poweroff"}:
        return "disk or power control"
    if (name == "dd" and any(token.startswith("of=/dev/") for token in tokens)) or (
        name == "init" and tokens[:1] in (["0"], ["6"])
    ):
        return "disk or power control"
    if name in {"chmod", "chown"} and "-R" in tokens and "777" in tokens:
        return "recursive world-writable permissions"
    if name == "chmod" and tokens[:2] == ["777", "/"]:
        return "world-writable root"
    return None
