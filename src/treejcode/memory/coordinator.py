"""Own the lifetime of post-turn work without sharing conversation state."""

import asyncio
import logging
from collections.abc import Callable, Sequence
from typing import Literal

from treejcode.core.events import AgentEvent, MemoryUpdatedEvent
from treejcode.llm.base import LLMClient
from treejcode.memory.consolidator import MemoryConsolidator
from treejcode.memory.extractor import MemoryExtractor
from treejcode.memory.provider import MemoryPromptProvider
from treejcode.memory.store import ExtractionResult, MemoryStore
from treejcode.session import RecoveredSession, SessionManager


class MemoryCoordinator:
    def __init__(
        self,
        client: LLMClient,
        store: MemoryStore,
        session_manager: SessionManager | None = None,
        *,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self.prompt_provider = MemoryPromptProvider(store)
        self._extractor = (
            MemoryExtractor(client, store) if store.config.auto_memory_enabled else None
        )
        self._consolidator = (
            MemoryConsolidator(client, store, session_manager, clock=clock)
            if session_manager and store.config.consolidation_enabled
            else None
        )
        self._tasks: set[asyncio.Task[None]] = set()
        self._closed = False
        self._listener: Callable[[AgentEvent], None] | None = None

    def set_background_event_listener(self, listener: Callable[[AgentEvent], None] | None) -> None:
        self._listener = listener

    async def initialize(self, *, recovered_session: RecoveredSession | None = None) -> None:
        if recovered_session and recovered_session.is_stale:
            self.prompt_provider.set_stale_session_notice(
                last_active_ms=recovered_session.last_active_ms,
                elapsed_hours=recovered_session.elapsed_hours,
            )
        await self.refresh_prompt_snapshot()

    async def refresh_prompt_snapshot(self) -> None:
        await self.prompt_provider.refresh()

    def schedule_post_turn(self, user: str, assistant: str, tools: Sequence[str]) -> None:
        if self._closed or not (self._extractor or self._consolidator):
            return
        task = asyncio.create_task(self._post_turn(user, assistant, tuple(tools)))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _post_turn(self, user: str, assistant: str, tools: tuple[str, ...]) -> None:
        try:
            if self._extractor:
                self._notify("extraction", await self._extractor.extract(user, assistant, tools))
            if self._consolidator:
                self._notify("consolidation", await self._consolidator.run())
        except Exception:
            logging.getLogger(__name__).exception("Background memory update failed")

    def _notify(
        self, source: Literal["extraction", "consolidation"], result: ExtractionResult
    ) -> None:
        if self._listener and result.changed and not self._closed:
            self._listener(
                MemoryUpdatedEvent(
                    source=source,
                    added=result.added,
                    updated=result.updated,
                    deleted=result.deleted,
                )
            )

    async def aclose(self) -> None:
        self._closed = True
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
