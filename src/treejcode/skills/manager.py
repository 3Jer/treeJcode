import asyncio
from pathlib import Path
from threading import RLock

from treejcode.config import SecurityConfig, SkillConfig

from .loader import discover_skills, list_skill_resources
from .models import SkillDiscoveryResult, SkillDocument, SkillError, SkillLoadWarning, SkillMetadata
from .parser import read_skill_body


class SkillManager:
    def __init__(
        self,
        cwd: Path,
        security_config: SecurityConfig,
        config: SkillConfig | None = None,
        *,
        builtin_dir: Path | None = None,
    ) -> None:
        self._cwd = cwd
        self._security = security_config
        self._config = config or SkillConfig()
        self._builtin = builtin_dir
        self._lock = RLock()
        self._refresh = asyncio.Lock()
        self._generation = 0
        self._snapshot = SkillDiscoveryResult({}, ())

    @property
    def enabled(self) -> bool:
        return self._config.enabled

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def discover_sync(self) -> SkillDiscoveryResult:
        if not self.enabled:
            return SkillDiscoveryResult({}, ())
        return discover_skills(self._cwd, self._security, self._config, builtin_dir=self._builtin)

    async def initialize(self) -> SkillDiscoveryResult:
        async with self._refresh:
            if not self.generation:
                return await self._scan()
            with self._lock:
                return SkillDiscoveryResult(self._snapshot.skills.copy(), self._snapshot.warnings)

    async def reload(self) -> SkillDiscoveryResult:
        async with self._refresh:
            return await self._scan()

    async def _scan(self) -> SkillDiscoveryResult:
        result = await asyncio.to_thread(self.discover_sync)
        with self._lock:
            self._snapshot = SkillDiscoveryResult(result.skills.copy(), result.warnings)
            self._generation += 1
        return result

    def list_skills(self) -> tuple[SkillMetadata, ...]:
        with self._lock:
            return tuple(sorted(self._snapshot.skills.values(), key=lambda s: s.name))

    def get_metadata(self, name: str) -> SkillMetadata | None:
        with self._lock:
            return self._snapshot.skills.get(name)

    def warnings(self) -> tuple[SkillLoadWarning, ...]:
        with self._lock:
            return self._snapshot.warnings

    def read_only_roots(self) -> tuple[Path, ...]:
        return tuple(dict.fromkeys(m.base_dir for m in self.list_skills() if m.is_directory))

    async def load_document(self, name: str) -> SkillDocument:
        if not self.generation:
            await self.initialize()
        if not (meta := self.get_metadata(name)):
            raise SkillError(f"Unknown skill '{name}'.")
        return await asyncio.to_thread(self._load, meta)

    def _load(self, meta: SkillMetadata) -> SkillDocument:
        body, cut = read_skill_body(meta, config=self._config)
        resources = list_skill_resources(meta, config=self._config)
        return SkillDocument(meta, body, resources, cut)

    def format_skill_prompt(self, doc: SkillDocument, args: str = "") -> str:
        meta = doc.metadata
        lines = [f'<skill name="{meta.name}" mode="{meta.mode}">', doc.body]
        if meta.is_directory:
            lines.extend(
                [
                    "",
                    f"Base directory: {meta.base_dir}",
                    "Read companion files on demand with ReadFile:",
                ]
            )
            lines.extend(f"- {path}" for path in doc.resources)
        lines.append("</skill>")
        if args.strip():
            lines.extend(["", f"补充关注点：{args.strip()}"])
        return "\n".join(lines)
