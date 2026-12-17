"""In-process event wake-ups for SSE/stream readers (P1-01).

EventStore.append notifies listeners for a thread so follow streams wake
immediately instead of polling every delta; cross-process writers are still
covered by the reader's bounded DB poll interval.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator


class EventBus:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: dict[str, set[tuple[asyncio.AbstractEventLoop, asyncio.Event]]] = {}

    def subscribe(self, thread_id: str) -> tuple[asyncio.AbstractEventLoop, asyncio.Event]:
        loop = asyncio.get_running_loop()
        event = asyncio.Event()
        with self._lock:
            self._subs.setdefault(thread_id, set()).add((loop, event))
        return loop, event

    def unsubscribe(
        self, thread_id: str, loop: asyncio.AbstractEventLoop, event: asyncio.Event,
    ) -> None:
        with self._lock:
            bucket = self._subs.get(thread_id)
            if bucket is None:
                return
            bucket.discard((loop, event))
            if not bucket:
                self._subs.pop(thread_id, None)

    def notify(self, thread_id: str) -> None:
        with self._lock:
            targets = list(self._subs.get(thread_id, ()))
        for loop, event in targets:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                # loop closed during shutdown
                continue

    def subscriber_count(self, thread_id: str) -> int:
        with self._lock:
            return len(self._subs.get(thread_id, ()))

    def __iter__(self) -> Iterator[str]:
        with self._lock:
            return iter(list(self._subs))


bus = EventBus()

__all__ = ["EventBus", "bus"]
