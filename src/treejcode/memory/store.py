"""Project-scoped YAML memories and deterministic prompt index."""

import asyncio
import os
import re
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from treejcode._disk import check_directory, finish_io, is_private_file
from treejcode.config import MemoryConfig, SecurityConfig

type MemoryType = Literal["user", "feedback", "project", "reference"]
MEMORY_FILENAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}\.md$")


def validate_filename(filename: str) -> str:
    if not MEMORY_FILENAME_RE.fullmatch(filename) or filename.lower() == "memory.md":
        raise ValueError("Invalid memory filename")
    return filename


def atomic_write(path: Path, text: str, *, create_only: bool = False) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".mem-", delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(text.encode())
            f.flush()
        except BaseException:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        if create_only:
            # Publish a complete file only if the generated name is still free.
            os.link(temp, path)
        else:
            os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


class MemoryEntry(BaseModel):
    model_config = ConfigDict(frozen=True)
    filename: str
    name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    type: MemoryType
    body: str = Field(min_length=1)

    @field_validator("filename")
    @classmethod
    def valid(cls, value: str) -> str:
        return validate_filename(value)

    def markdown(self) -> str:
        metadata = self.model_dump(exclude={"filename", "body"})
        header = yaml.safe_dump(metadata, sort_keys=False, allow_unicode=True)
        return f"---\n{header}---\n\n{self.body}"


@dataclass(frozen=True)
class ExtractionResult:
    added: tuple[str, ...] = ()
    updated: tuple[str, ...] = ()
    deleted: tuple[str, ...] = ()
    error: str | None = None

    @property
    def changed(self) -> bool:
        return bool(self.added or self.updated or self.deleted)


def _one_line(text: str) -> str:
    return " ".join(text.split())


class MemoryStore:
    def __init__(self, cwd: Path, security_config: SecurityConfig, config: MemoryConfig) -> None:
        self.cwd = cwd
        self.security_config = security_config
        self.config = config
        self.memory_dir = cwd / security_config.project_config_dir_name / "memory"
        self.index_path = self.memory_dir / "MEMORY.md"
        self.lock = asyncio.Lock()

    def paths(self) -> list[Path]:
        check_directory(self.cwd, self.memory_dir)
        return sorted(
            p
            for p in self.memory_dir.glob("*.md")
            if MEMORY_FILENAME_RE.fullmatch(p.name) and p.name != "memory.md" and is_private_file(p)
        )

    def _read(self, filename: str) -> MemoryEntry | None:
        path = self.memory_dir / validate_filename(filename)
        check_directory(self.cwd, self.memory_dir)
        if not is_private_file(path):
            return None
        try:
            text = path.read_text(encoding="utf-8")
            if not text.startswith("---\n"):
                return None
            header, marker, body = text[4:].partition("\n---\n")
            fields = yaml.safe_load(header)
            if marker and isinstance(fields, dict):
                return MemoryEntry.model_validate(
                    {**fields, "filename": filename, "body": body.removeprefix("\n")}
                )
        except (OSError, UnicodeError, ValidationError, yaml.YAMLError):
            return None
        return None

    async def read(self, filename: str) -> MemoryEntry | None:
        return await asyncio.to_thread(self._read, filename)

    def entries(self) -> list[MemoryEntry]:
        return [entry for path in self.paths() if (entry := self._read(path.name))]

    def _line(self, entry: MemoryEntry) -> str:
        limit = self.config.index_entry_max_chars
        name = _one_line(entry.name).replace("[", "(").replace("]", ")")
        space = limit - len(entry.filename) - 9
        if space < 1:
            return ""
        return f"- [{name[:space]}]({entry.filename}) — {_one_line(entry.description)}"[:limit]

    def _bounded(self, lines: Sequence[str], *, warn: bool) -> str:
        config = self.config
        kept = []
        used = 0
        for line in lines:
            size = len(line.encode()) + 1
            if len(kept) >= config.index_max_lines or used + size > config.index_max_bytes:
                if warn:
                    while True:
                        warning = (
                            f"[MEMORY.md truncated: showing first {len(kept)} lines; read "
                            f"{self.security_config.project_config_dir_name}/memory/MEMORY.md "
                            "for full index]"
                        )
                        if (
                            len(kept) < config.index_max_lines
                            and used + len(warning.encode()) + 1 <= config.index_max_bytes
                        ):
                            kept.append(warning)
                            break
                        if not kept:
                            break
                        used -= len(kept.pop().encode()) + 1
                break
            kept.append(line)
            used += size
        return "".join(line + "\n" for line in kept)

    def rebuild_index(self, *, prune: bool = False) -> None:
        lines = [line for entry in self.entries() if (line := self._line(entry))]
        text = self._bounded(lines, warn=False) if prune else "".join(line + "\n" for line in lines)
        atomic_write(self.index_path, text)

    def _index(self) -> str:
        check_directory(self.cwd, self.memory_dir)
        if not is_private_file(self.index_path):
            return ""
        with self.index_path.open(encoding="utf-8", errors="replace") as f:
            lines = f.read(self.config.index_max_bytes + 1).splitlines()
        return self._bounded(lines, warn=True)

    async def load_index_for_prompt(self) -> str:
        return await asyncio.to_thread(self._index)

    def _apply(self, actions: Sequence[MemoryEntry | str]) -> ExtractionResult:
        check_directory(self.cwd, self.memory_dir)
        added, updated, deleted = [], [], []
        # Last action on the same filename wins within one response.
        distinct = {a if isinstance(a, str) else a.filename: a for a in actions}
        errors = []
        for filename, entry in distinct.items():
            path = self.memory_dir / validate_filename(filename)
            try:
                if isinstance(entry, str):
                    if is_private_file(path):
                        path.unlink()
                        deleted.append(filename)
                    continue
                if self._read(filename) == entry:
                    continue
                self.memory_dir.mkdir(parents=True, exist_ok=True)
                changes = updated if path.exists() else added
                atomic_write(path, entry.markdown())
                changes.append(filename)
            except OSError as exc:
                if len(distinct) == 1:
                    raise
                errors.append(str(exc))
        result = ExtractionResult(
            tuple(added), tuple(updated), tuple(deleted), error="; ".join(errors) or None
        )
        if result.changed:
            self.rebuild_index()
        return result

    async def apply(self, actions: Sequence[MemoryEntry | str]) -> ExtractionResult:
        async with self.lock:
            return await finish_io(lambda: self._apply(actions))

    async def upsert(self, entry: MemoryEntry, *, create_only: bool = False) -> ExtractionResult:
        if not create_only:
            return await self.apply([entry])

        def create() -> ExtractionResult:
            check_directory(self.cwd, self.memory_dir)
            self.memory_dir.mkdir(parents=True, exist_ok=True)
            atomic_write(
                self.memory_dir / validate_filename(entry.filename),
                entry.markdown(),
                create_only=True,
            )
            self.rebuild_index()
            return ExtractionResult(added=(entry.filename,))

        async with self.lock:
            return await finish_io(create)

    async def delete(self, filename: str) -> bool:
        return bool((await self.apply([validate_filename(filename)])).deleted)
