"""Command-line entry point for treeJcode."""

import sys

from pydantic import ValidationError

from treejcode.config import AppConfig
from treejcode.llm.base import create_llm_client
from treejcode.session.manager import ConversationManager
from treejcode.ui.app import TreeJCodeApp


def main() -> int:
    try:
        config = AppConfig.from_env().llm
    except ValidationError as exc:
        print(f"Invalid treeJcode configuration. {exc}", file=sys.stderr)
        return 2

    if not config.api_key.strip():
        fallback = f"{config.provider.upper()}_API_KEY"
        print(f"Set TREEJCODE_API_KEY or {fallback} in the environment or .env.", file=sys.stderr)
        return 2

    client = create_llm_client(config)
    TreeJCodeApp(client, ConversationManager(), config.system_prompt).run()
    return 0
