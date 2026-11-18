"""Bounded inspection queue.

A part occupies a slot from production until its verdict is recorded, so the
capacity bounds all unresolved parts (waiting and currently being inspected).
Ordering is strictly FIFO. Items are any object with `pid` and `status`.
"""

from __future__ import annotations

from collections import deque
from typing import Any, Iterator


class QueueFull(RuntimeError):
    pass


class InspectionQueue:
    def __init__(self, capacity: int) -> None:
        if capacity < 1:
            raise ValueError("capacity must be >= 1")
        self.capacity = capacity
        self._items: deque[Any] = deque()

    def __len__(self) -> int:
        return len(self._items)

    @property
    def is_full(self) -> bool:
        return len(self._items) >= self.capacity

    def push(self, item: Any) -> None:
        if self.is_full:
            raise QueueFull(f"queue full ({self.capacity})")
        self._items.append(item)

    def next_queued(self) -> Any | None:
        """Oldest item that has not been dispatched yet."""
        for item in self._items:
            if item.status == "QUEUED":
                return item
        return None

    def remove(self, pid: str) -> None:
        for index, item in enumerate(self._items):
            if item.pid == pid:
                del self._items[index]
                return

    def items(self) -> Iterator[Any]:
        return iter(list(self._items))
