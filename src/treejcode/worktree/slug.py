import re
from uuid import uuid4

from .models import WorktreeError

_SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
EPHEMERAL_SLUG_PATTERNS = (
    re.compile(r"team\+[A-Za-z0-9._-]+\+[A-Za-z0-9._-]+-[0-9a-f]{4}"),
    re.compile(r"agent-[0-9a-f]{6,}"),
    re.compile(r"wf_[0-9a-f-]+"),
)


def validate_slug(name: str) -> str:
    if (
        len(name) > 64
        or ".." in name
        or any(
            not _SEGMENT.fullmatch(part) or part.endswith((".", ".lock"))
            for part in name.split("/")
        )
    ):
        raise WorktreeError(f"Invalid worktree name: {name!r}")
    return name


def flatten_slug(name: str) -> str:
    return validate_slug(name).replace("/", "+")


def branch_name_for_slug(name: str) -> str:
    return "worktree-" + flatten_slug(name)


def is_ephemeral_slug(flat_slug: str) -> bool:
    return any(pattern.fullmatch(flat_slug) for pattern in EPHEMERAL_SLUG_PATTERNS)


def generate_agent_slug() -> str:
    return f"agent-{uuid4().hex[:6]}"


def generate_team_slug(team_name: str, member_name: str) -> str:
    return validate_slug(f"team/{team_name}/{member_name}-{uuid4().hex[:4]}")
