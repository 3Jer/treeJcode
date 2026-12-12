"""Command-line entry point for treeJcode."""

import sys
from pathlib import Path

from pydantic import ValidationError

from treejcode.config import AppConfig
from treejcode.core import AgentLoop
from treejcode.llm.base import create_llm_client
from treejcode.mcp import MCPManager
from treejcode.security.os_sandbox import OsSandbox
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
    sandbox = OsSandbox(app_config.security)
    cwd = Path.cwd()
    agent = AgentLoop(
        client=client,
        conversation=ConversationManager(),
        registry=setup_default_tools(ToolRegistry(), bash_command_wrapper=sandbox),
        tool_context=ToolContext(cwd=cwd),
        config=app_config.agent,
        compaction_config=app_config.compaction,
        context_window_tokens=config.context_window_tokens,
        base_system_prompt=config.system_prompt,
        security_config=app_config.security,
        sandbox=sandbox,
        interactive_permissions=True,
        mcp_manager=MCPManager(
            cwd=cwd, security_config=app_config.security, settings=app_config.mcp
        ),
    )
    TreeJCodeApp(agent).run()
    return 0
