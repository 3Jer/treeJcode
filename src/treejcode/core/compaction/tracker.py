from collections import OrderedDict
from itertools import islice
from pathlib import Path
from typing import Any

from treejcode.tools import ToolContext


class FileAccessTracker:
    def __init__(self) -> None:
        self._paths: OrderedDict[Path, None] = OrderedDict()

    def record_tool_access(
        self,
        tool_name: str,
        params: dict[str, Any],
        ctx: ToolContext,
        *,
        is_error: bool,
        spill_root: Path | None = None,
    ) -> None:
        name = params.get("path")
        if (
            is_error
            or tool_name not in ("ReadFile", "WriteFile", "EditFile")
            or not isinstance(name, str)
        ):
            return
        try:
            approved = ctx.cwd / name
            path = approved.resolve()
            if Path(name).is_absolute() and path != approved:
                return
            if path.is_dir() or (spill_root and path.is_relative_to(spill_root.resolve())):
                return
        except (OSError, ValueError, RuntimeError):
            return
        self._paths[path] = None
        self._paths.move_to_end(path)

    def recent_paths(self, limit: int) -> list[Path]:
        return list(islice(reversed(self._paths), max(0, limit)))

    def clear(self) -> None:
        self._paths.clear()
