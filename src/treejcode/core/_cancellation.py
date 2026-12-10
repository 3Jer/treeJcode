"""Race in-flight work against a single per-run cancellation signal."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine, Iterator, Sequence
from contextlib import contextmanager
from types import TracebackType
from typing import Any, Self


class RunCancelled(Exception):
    """The caller requested cancellation through the run's event."""


async def join_tasks(*tasks: asyncio.Task[Any]) -> None:
    """Wait for task cleanup even if the caller is cancelled while joining."""
    joined = asyncio.gather(*tasks, return_exceptions=True)
    interrupted: asyncio.CancelledError | None = None
    while not joined.done():
        try:
            await asyncio.shield(joined)
        except asyncio.CancelledError as exc:
            interrupted = exc
    if interrupted is not None:
        raise interrupted


class Cancellation:
    def __init__(self, event: asyncio.Event | None) -> None:
        self._event = event
        self._signal: asyncio.Task[bool] | None = None

    async def __aenter__(self) -> Self:
        if self._event is not None:
            self._signal = asyncio.create_task(self._event.wait())
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._signal is not None:
            self._signal.cancel()
            await join_tasks(self._signal)

    def check(self) -> None:
        if self._event is not None and self._event.is_set():
            raise RunCancelled

    async def wait[T](self, work: Coroutine[Any, Any, T]) -> T:
        task = asyncio.create_task(work)
        try:
            if self._signal is None:
                return await asyncio.shield(task)
            self.check()
            await asyncio.wait((task, self._signal), return_when=asyncio.FIRST_COMPLETED)
            self.check()
            return task.result()
        finally:
            if not task.done():
                if not task.cancelling():
                    task.cancel()
                await join_tasks(task)
            elif not task.cancelled():
                task.exception()

    @contextmanager
    def cancel_tasks_on_request[T](self, tasks: Sequence[asyncio.Task[T]]) -> Iterator[None]:
        def cancel_tasks(signal: asyncio.Future[bool]) -> None:
            if not signal.cancelled():
                for task in tasks:
                    if not task.done() and not task.cancelling():
                        task.cancel()

        if self._signal is not None:
            self._signal.add_done_callback(cancel_tasks)
        try:
            yield
        finally:
            if self._signal is not None:
                self._signal.remove_done_callback(cancel_tasks)
