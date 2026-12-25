"""Single-writer persistence.

All log records are queued and written by one task, so JSON Lines files are never
written concurrently. Files (relative to storage.dir):

    events.jsonl       operator-visible events (state, parts, jobs, faults, metrics)
    comm.jsonl         every application message in and out, with message IDs
    serial_raw.jsonl   raw SLIP/ATR frames (hex) and decoded serial messages
    diag.jsonl         diagnostics: invalid input, retries, disconnects, errors
    security.jsonl     rejected or unauthorized application commands
    batches/<id>.json  final batch reports (atomic write)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_STREAM_FILES = {
    "events": "events.jsonl",
    "comm": "comm.jsonl",
    "serial_raw": "serial_raw.jsonl",
    "diag": "diag.jsonl",
    "security": "security.jsonl",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Storage:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        (self.root / "batches").mkdir(parents=True, exist_ok=True)
        self._queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

    def record(self, stream: str, obj: dict[str, Any]) -> None:
        """Queue a JSON Lines record. Never blocks; safe to call from any callback."""
        if stream not in _STREAM_FILES:
            raise KeyError(f"unknown log stream {stream}")
        obj.setdefault("ts", _now())
        self._queue.put_nowait((stream, obj))

    def write_json(self, relpath: str, obj: dict[str, Any]) -> None:
        self._queue.put_nowait(("json", (relpath, obj)))

    async def run(self) -> None:
        while True:
            kind, payload = await self._queue.get()
            try:
                if kind == "json":
                    relpath, obj = payload
                    self._write_json(relpath, obj)
                else:
                    self._append(_STREAM_FILES[kind], payload)
            except OSError:
                log.exception("storage write failed")
            finally:
                self._queue.task_done()

    def _append(self, filename: str, obj: dict[str, Any]) -> None:
        with (self.root / filename).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(obj, ensure_ascii=True, separators=(",", ":")) + "\n")

    def _write_json(self, relpath: str, obj: dict[str, Any]) -> None:
        target = self.root / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=True), encoding="utf-8")
        os.replace(tmp, target)

    async def drain(self) -> None:
        """Wait until every queued record has been written (used in tests and shutdown)."""
        await self._queue.join()
