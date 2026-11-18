"""Event bus: sequences events, persists them, and fans them out to WebSocket clients."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from ..storage import Storage


def wall_clock() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class EventBus:
    def __init__(self, storage: Storage) -> None:
        self._storage = storage
        self._seq = 0
        self._subscribers: set[asyncio.Queue] = set()

    def publish(self, event_type: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        self._seq += 1
        event = {"seq": self._seq, "type": event_type, "ts": wall_clock(), "data": data or {}}
        self._storage.record("events", event)
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                # A slow client loses events; it re-synchronises via GET /api/status.
                pass
        return event

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=500)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.discard(queue)

    @property
    def last_seq(self) -> int:
        return self._seq
