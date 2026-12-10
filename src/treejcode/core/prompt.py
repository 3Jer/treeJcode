"""Minimal, deterministic system prompt assembly."""

from pathlib import Path
from typing import Protocol

from treejcode.config import AgentMode


class PromptBuilder(Protocol):
    def __call__(
        self,
        base_prompt: str | None,
        *,
        cwd: Path,
        os_name: str,
        mode: AgentMode,
        plan_file: str,
    ) -> str: ...


def build_system_prompt(
    base_prompt: str | None, *, cwd: Path, os_name: str, mode: AgentMode, plan_file: str
) -> str:
    sections = [
        (base_prompt or "").strip() or "You are treeJcode, a helpful AI coding assistant.",
        f"Environment:\n- Working directory: {cwd}\n- Operating system: {os_name}",
    ]
    if mode == "plan":
        sections.append(
            "Plan Mode is active. Inspect the codebase with the read-only tools ReadFile, Glob, "
            f"and Grep. Write the implementation plan only to {plan_file}. Do not modify any "
            "other files or run shell commands. Report the completed plan to the user."
        )
    return "\n\n".join(sections)
