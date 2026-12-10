"""Command-line entry point for treeJcode."""

import sys
from pathlib import Path

from pydantic import ValidationError

from treejcode.config import AppConfig
from treejcode.core import AgentLoop
from treejcode.llm.base import create_llm_client
from treejcode.session.manager import ConversationManager
from treejcode.tools import ToolContext, ToolRegistry, setup_default_tools
from treejcode.ui.app import TreeJCodeApp


def main() -> int:
    try:
        app_config = AppConfig.from_env()
    except ValidationError as exc:
        print(f"Invalid treeJcode configuration. {exc}", file=sys.stderr)
        return 2

    config = app_config.llm
    if not config.api_key.strip():
        fallback = f"{config.provider.upper()}_API_KEY"
        print(f"Set TREEJCODE_API_KEY or {fallback} in the environment or .env.", file=sys.stderr)
        return 2

    client = create_llm_client(config)
    agent = AgentLoop(
        client=client,
        conversation=ConversationManager(),
        registry=setup_default_tools(ToolRegistry()),
        tool_context=ToolContext(cwd=Path.cwd()),
        config=app_config.agent,
        base_system_prompt=config.system_prompt,
    )
    TreeJCodeApp(agent).run()
    return 0
