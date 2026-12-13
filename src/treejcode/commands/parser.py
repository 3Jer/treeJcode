from treejcode.commands.models import ParsedCommand


def parse_command(raw_input: str) -> ParsedCommand | None:
    stripped = raw_input.strip()
    if not stripped.startswith("/"):
        return None
    parts = stripped[1:].split(maxsplit=1)
    token = parts[0] if parts else ""
    if "/" in token:
        return None
    args = parts[1].strip() if len(parts) > 1 else ""
    return ParsedCommand(token.lower(), args, raw_input)
