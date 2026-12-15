"""Command-line entry point for treeJcode."""

import argparse
import asyncio
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from treejcode.config import AppConfig
from treejcode.core import AgentLoop
from treejcode.llm.base import create_llm_client
from treejcode.mcp import MCPManager
from treejcode.memory import MemoryCoordinator, MemoryStore
from treejcode.security.os_sandbox import OsSandbox
from treejcode.session import InvalidSessionIdError, SessionManager
from treejcode.session.manager import ConversationManager
from treejcode.tools import ToolContext, ToolRegistry, setup_default_tools
from treejcode.ui.app import TreeJCodeApp
from treejcode.worktree import WorktreeError
from treejcode.worktree.git_ops import resolve_repo_anchor


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="treejcode", allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--sessions", action="store_true", help="List saved sessions and exit")
    modes.add_argument(
        "--resume",
        nargs="?",
        const=True,
        metavar="SESSION_ID",
        help="Continue a saved session (latest by default)",
    )
    modes.add_argument("--no-session", action="store_true", help="Disable session persistence")
    parser.add_argument("--no-hooks", action="store_true", help="Disable lifecycle hooks")
    args = parser.parse_args(argv)
    try:
        app_config = AppConfig.from_env()
    except ValidationError as exc:
        print(f"Invalid treeJcode configuration. {exc}", file=sys.stderr)
        return 2

    if args.no_hooks:
        app_config = app_config.model_copy(
            update={"hooks": app_config.hooks.model_copy(update={"enabled": False})}
        )
    config = app_config.llm
    cwd = Path.cwd()
    root = cwd
    if app_config.worktree.enabled or app_config.team.enabled:
        try:
            anchor = asyncio.run(
                resolve_repo_anchor(cwd, timeout=app_config.worktree.git_timeout_seconds)
            )
            if anchor:
                root = anchor.repo_root
        except WorktreeError:
            pass
    manager = SessionManager(root, app_config.security, app_config.session)
    active = recovered = None
    try:
        if args.sessions:
            print("session_id            last_active (UTC)     messages  preview")
            for row in asyncio.run(manager.list_sessions()):
                date = datetime.fromtimestamp(row.last_active_ms / 1000, UTC)
                print(
                    f"{row.session_id}  {date:%Y-%m-%d %H:%M:%S}  "
                    f"{row.message_count:8}  {row.preview}"
                )
            return 0
        if args.resume is not None:
            sid = None if args.resume is True else args.resume
            active, recovered = asyncio.run(manager.resume_session(sid))
        elif args.no_session or not app_config.session.enabled:
            manager = None
        elif config.api_key.strip():
            active = asyncio.run(
                manager.create_session(provider=config.provider, model=config.model)
            )
    except (InvalidSessionIdError, OSError) as exc:
        print(f"Session error: {exc}", file=sys.stderr)
        return 2

    if not config.api_key.strip():
        fallback = f"{config.provider.upper()}_API_KEY"
        print(f"Set TREEJCODE_API_KEY or {fallback} in the environment or .env.", file=sys.stderr)
        return 2

    client = create_llm_client(config)
    sandbox = OsSandbox(app_config.security)
    store = MemoryStore(root, app_config.security, app_config.memory)
    agent = AgentLoop(
        client=client,
        session_manager=manager,
        active_session=active,
        recovered_session=recovered,
        memory_coordinator=MemoryCoordinator(client, store, manager),
        conversation=ConversationManager(),
        registry=setup_default_tools(ToolRegistry(), bash_command_wrapper=sandbox),
        tool_context=ToolContext(cwd=cwd),
        config=app_config.agent,
        compaction_config=app_config.compaction,
        skill_config=app_config.skills,
        hook_config=app_config.hooks,
        subagent_config=app_config.subagents,
        worktree_config=app_config.worktree,
        team_config=app_config.team,
        anchor_root=root,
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
