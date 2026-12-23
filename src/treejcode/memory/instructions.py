"""Read layered, workspace-bounded instruction files once per snapshot."""

import asyncio
import codecs
import re
from dataclasses import dataclass
from pathlib import Path

from treejcode._disk import is_private_file
from treejcode.config import MemoryConfig, SecurityConfig
from treejcode.security.path_sandbox import PathResolutionError, config_roots, resolve_sandbox_path

_SUFFIXES = (".md", ".markdown", ".txt", ".rst", ".yaml", ".yml", ".json", ".toml")
_TRUNCATED = "\n<!-- Project instructions truncated to fit character budget -->"


@dataclass(frozen=True)
class LoadedInstructions:
    text: str = ""
    warnings: tuple[str, ...] = ()
    truncated: bool = False


def _read(path: Path, limit: int) -> str:
    if not path.exists():
        raise FileNotFoundError(path)
    if not is_private_file(path):
        raise ValueError("Expected a regular file")
    with path.open("rb") as stream:
        data = stream.read(4 * (limit + 1))
    if b"\x00" in data:
        raise ValueError("Binary file")
    # A byte-limited read may end in the middle of a UTF-8 character.
    return codecs.getincrementaldecoder("utf-8")().decode(data, final=len(data) < 4 * (limit + 1))


def _directive(line: str) -> str | None:
    if match := re.fullmatch(r"@include\s+(\S+)", line):
        raw = match[1]
        if len(raw) >= 2 and raw[0] in ("'", '"') and raw[-1] == raw[0]:
            return raw[1:-1]
        return raw
    if match := re.fullmatch(r"@(\S+)", line):
        raw = match[1]
        if "/" in raw or raw.endswith(_SUFFIXES):
            return raw
    return None


def resolve_includes(
    content: str,
    *,
    base_dir: Path,
    root_dir: Path,
    max_depth: int,
    visited: set[Path],
    depth: int = 0,
    limit: int = 64_000,
) -> tuple[str, list[str]]:
    root = resolve_sandbox_path(".", root_dir)
    warnings = []
    lines = []
    fence = ""
    remaining = limit
    for line in content.splitlines(keepends=True):
        if remaining < 0:
            break
        stripped = line.strip()
        if fence:
            if stripped.startswith(fence) and not stripped.strip(fence[0]):
                fence = ""
        elif match := re.match(r"(`{3,}|~{3,})", stripped):
            fence = match[1]
        elif (raw := _directive(stripped)) is not None:
            issue = None
            try:
                if depth >= max_depth:
                    issue = f"skipped: max depth exceeded ({raw})"
                else:
                    target = resolve_sandbox_path(raw, base_dir)
                    if not target.is_relative_to(root):
                        issue = f"blocked: path outside allowed root ({raw})"
                    elif target in visited:
                        issue = f"skipped: already included ({raw})"
                    else:
                        child = _read(target, remaining)
                        visited.add(target)
                        expanded, notes = resolve_includes(
                            child,
                            base_dir=target.parent,
                            root_dir=root,
                            max_depth=max_depth,
                            visited=visited,
                            depth=depth + 1,
                            limit=remaining,
                        )
                        warnings.extend(notes)
            except PathResolutionError:
                issue = f"blocked: invalid path ({raw})"
            except FileNotFoundError:
                issue = f"missing: {raw}"
            except (OSError, ValueError):
                issue = f"skipped: unreadable or non-text file ({raw})"
            if issue:
                warnings.append(issue)
                expanded = f"<!-- @include {issue} -->"
            line = expanded + ("\n" if line.endswith("\n") and not expanded.endswith("\n") else "")
        lines.append(line[: remaining + 1])
        remaining -= len(line)
    return "".join(lines), warnings


def _load(cwd: Path, security_config: SecurityConfig, config: MemoryConfig) -> LoadedInstructions:
    global_dir = config_roots(cwd, security_config)[1]
    sections = []
    warnings = []
    limit = config.max_instructions_chars
    for tier, root, name in (
        ("global", global_dir, "AGENTS.md"),
        ("project", cwd, "AGENTS.md"),
        ("project", cwd, f"{security_config.project_config_dir_name}/AGENTS.md"),
        ("local", cwd, "AGENTS.local.md"),
    ):
        try:
            path = resolve_sandbox_path(name, root)
            if not path.is_relative_to(resolve_sandbox_path(".", root)):
                warnings.append(f"Blocked {name} outside allowed root")
                continue
            content = _read(path, limit)
            expanded, notes = resolve_includes(
                content,
                base_dir=path.parent,
                root_dir=root,
                max_depth=config.max_include_depth,
                visited={path},
                limit=limit,
            )
        except FileNotFoundError:
            continue
        except (ValueError, OSError):
            warnings.append(f"Skipped unreadable instruction file {name}")
            continue
        warnings.extend(notes)
        sections.append(f"<!-- Instruction source: {tier} ({name}) -->\n{expanded}")

    text = "\n\n".join(sections)
    if len(text) > limit:
        # Keep the highest-priority sections intact before fitting a lower-tier prefix.
        remaining = limit - len(_TRUNCATED)
        kept = []
        for section in reversed(sections):
            if len(section) > remaining:
                if remaining > section.index("\n") + 1:
                    kept.append(section[:remaining])
                break
            kept.append(section)
            remaining -= len(section) + 2
        text = "\n\n".join(reversed(kept)) + _TRUNCATED
        return LoadedInstructions(text, tuple(warnings), True)
    return LoadedInstructions(text, tuple(warnings))


async def load_instructions(
    cwd: Path, security_config: SecurityConfig, config: MemoryConfig
) -> LoadedInstructions:
    if not config.instructions_enabled:
        return LoadedInstructions()
    return await asyncio.to_thread(_load, cwd, security_config, config)
