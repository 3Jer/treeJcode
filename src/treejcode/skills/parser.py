import re
from pathlib import Path
from typing import Any

import yaml

from treejcode.config import SkillConfig

from .models import SkillError, SkillMetadata, SkillMode, SkillSource

SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$", re.ASCII)
MAX_RAW_SKILL_FILE_BYTES = 1_048_576
_DELIMITER = re.compile(r"^---[ \t]*\r?$", re.MULTILINE)


def parse_frontmatter(raw_text: str) -> tuple[dict[str, Any], str]:
    text = raw_text.removeprefix("\ufeff")
    if not (opening := _DELIMITER.match(text)):
        raise SkillError("Missing opening YAML frontmatter delimiter '---'.")
    if not (closing := _DELIMITER.search(text, opening.end())):
        raise SkillError("Missing closing YAML frontmatter delimiter '---'.")
    try:
        data = yaml.safe_load(text[opening.end() : closing.start()])
    except (yaml.YAMLError, ValueError, RecursionError, OverflowError) as exc:
        raise SkillError(f"Invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise SkillError("Expected a YAML mapping.")
    return data, text[closing.end() :].strip()


def _read(path: Path, base_dir: Path) -> tuple[dict[str, Any], str]:
    try:
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(base_dir) or not resolved.is_file():
            raise SkillError(f"Unsafe skill path: {path}")
        with resolved.open("rb") as stream:
            raw = stream.read(MAX_RAW_SKILL_FILE_BYTES + 1)
        if len(raw) > MAX_RAW_SKILL_FILE_BYTES:
            raise SkillError("Skill exceeds 1 MiB.")
        return parse_frontmatter(raw.decode("utf-8"))
    except (OSError, RuntimeError, UnicodeError) as exc:
        raise SkillError(f"Cannot read skill at {path}: {exc}") from exc


def _required_string(value: object, key: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SkillError(f"Expected non-empty string for '{key}'.")
    return value.strip()


def load_skill_metadata(
    entry_path: Path,
    source: SkillSource,
    *,
    base_dir: Path,
    is_directory: bool,
    config: SkillConfig,
) -> SkillMetadata:
    data, _ = _read(entry_path, base_dir)
    name, mode, tools, model = _execution_fields(data)
    desc = " ".join(_required_string(data.get("description"), "description").split())
    if len(desc) > config.max_description_chars:
        desc = desc[: config.max_description_chars - 1].rstrip() + "…"
    return SkillMetadata(name, desc, mode, tools, model, source, entry_path, base_dir, is_directory)


def _execution_fields(
    data: dict[str, Any],
) -> tuple[str, SkillMode, tuple[str, ...] | None, str | None]:
    name = _required_string(data.get("name"), "name")
    if not SKILL_NAME_RE.fullmatch(name):
        raise SkillError(f"Invalid skill name: {name!r}.")
    mode = data.get("mode", "inline")
    if mode not in ("inline", "fork"):
        raise SkillError("Expected mode 'inline' or 'fork'.")
    if "allowedTools" in data and "allowed_tools" in data:
        raise SkillError("Specify either 'allowedTools' or 'allowed_tools', not both.")
    tools = None
    if "allowedTools" in data or "allowed_tools" in data:
        values = data.get("allowedTools", data.get("allowed_tools"))
        if not isinstance(values, list):
            raise SkillError("Expected a list for 'allowedTools'.")
        tools = tuple(dict.fromkeys(_required_string(v, "allowedTools") for v in values))
    model = data.get("model")
    if model is not None:
        model = _required_string(model, "model")
    return name, mode, tools, model


def read_skill_body(metadata: SkillMetadata, *, config: SkillConfig) -> tuple[str, bool]:
    data, body = _read(metadata.entry_path, metadata.base_dir)
    if _execution_fields(data) != (
        metadata.name,
        metadata.mode,
        metadata.allowed_tools,
        metadata.model,
    ):
        raise SkillError("Skill execution settings changed. Run /skills reload before invoking it.")
    raw = body.encode("utf-8")
    limit = config.max_body_bytes
    if len(raw) <= limit:
        return body, False
    prefix = raw[:limit].decode("utf-8", "ignore")
    return prefix + f"\n\n[Skill body truncated at {limit} bytes]", True
