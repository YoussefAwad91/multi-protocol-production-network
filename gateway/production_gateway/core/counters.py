"""Persistent identifier counters.

Counters are written to disk BEFORE the identifier is handed out, so a crash
or restart can never reuse an identifier. Writes are atomic (temp file + replace).
Only the orchestrator task allocates identifiers, so no locking is required.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from ..protocol.identifiers import MAX_NUMBER, IdError

_PREFIXES = ("P", "J", "C", "B")


class IdAllocator:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
        else:
            data = {}
        self._next = {p: int(data.get(p, 1)) for p in _PREFIXES}
        self._persist()

    def allocate(self, prefix: str, count: int = 1) -> int:
        """Reserve `count` consecutive numbers and return the first one."""
        if prefix not in _PREFIXES:
            raise IdError(f"unknown prefix {prefix}")
        first = self._next[prefix]
        last = first + count - 1
        if last > MAX_NUMBER:
            raise IdError(f"{prefix} namespace exhausted")
        self._next[prefix] = last + 1
        self._persist()
        return first

    def peek(self, prefix: str) -> int:
        return self._next[prefix]

    def _persist(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._next, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)
