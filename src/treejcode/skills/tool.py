from collections.abc import Awaitable, Callable
from typing import Any

from treejcode.tools import BaseTool, ToolContext, ToolResult

from .manager import SkillManager
from .models import SkillDocument, SkillError


class LoadSkillTool(BaseTool):
    def __init__(
        self,
        manager: SkillManager,
        *,
        on_inline_loaded: Callable[[SkillDocument], None],
        run_fork: Callable[[SkillDocument, str], Awaitable[ToolResult]],
    ) -> None:
        self._manager = manager
        self._activate = on_inline_loaded
        self._run_fork = run_fork
        super().__init__(
            name="LoadSkill",
            description=(
                "Load a skill's full SOP instructions by name when the user's task matches one of "
                "the available skills listed in the skill catalog. For inline skills, returns "
                "the complete instructions (and companion resource paths for directory skills) "
                "to follow in the current conversation. For fork skills, executes the skill "
                "in an isolated context and returns the final result."
            ),
            category="read",
            is_concurrency_safe=False,
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Exact name from the skill catalog."},
                    "args": {
                        "type": "string",
                        "description": "Optional user details or focus instructions.",
                    },
                },
                "required": ["name"],
                "additionalProperties": False,
            },
            execute_fn=self._load,
        )

    async def _load(self, params: dict[str, Any], ctx: ToolContext) -> ToolResult:
        name = params["name"]
        args = params.get("args", "")
        try:
            doc = await self._manager.load_document(name)
        except (SkillError, OSError) as exc:
            if self._manager.get_metadata(name) is None:
                names = ", ".join(s.name for s in self._manager.list_skills()) or "(none)"
                return ToolResult(
                    content=f"Unknown skill '{name}'. Available skills: {names}.", is_error=True
                )
            return ToolResult(content=str(exc), is_error=True)
        if doc.metadata.mode == "fork":
            return await self._run_fork(doc, args)
        self._activate(doc)
        return ToolResult(
            content=self._manager.format_skill_prompt(doc, args),
            metadata={
                "skill": name,
                "mode": "inline",
                "base_dir": str(doc.metadata.base_dir) if doc.metadata.is_directory else None,
            },
        )
