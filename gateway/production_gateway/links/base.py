"""Abstract device link.

A link owns one physical or logical connection to one ESP32 and exposes:

    send_message(dict)  queue a JSON envelope for transmission (non-blocking)
    reset()             force the connection to be re-established

and emits events into the orchestrator inbox with `post(...)`:

    ("link_connected", device, session)
    ("link_disconnected", device, reason)
    ("link_message", device, message_dict)      inbound, validated envelope
    ("link_delivered", device, mid)             transport-level delivery evidence
    ("link_tx_failed", device, mid)             transmission gave up (app retries take over)

Transmission is performed by a single worker task per link, so messages leave
in order and a slow transport never blocks the orchestrator.
"""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from typing import Any, Callable

log = logging.getLogger(__name__)

Post = Callable[[tuple], None]
Record = Callable[[str, dict[str, Any]], None]


class LinkDown(Exception):
    """The device is not connected, or the transport failed while sending."""


class DeviceLink(ABC):
    def __init__(self, name: str, post: Post, record: Record) -> None:
        self.name = name
        self._post = post
        self._record = record
        self.connected = False
        self._txq: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._tx_task: asyncio.Task | None = None
        self._session: str | None = None

    # ----- public API used by the orchestrator -----------------------------
    def send_message(self, msg: dict[str, Any]) -> None:
        if not self.connected:
            raise LinkDown(f"device {self.name} is not connected")
        self._txq.put_nowait(msg)

    async def start(self) -> None:
        self._tx_task = asyncio.create_task(self._tx_worker(), name=f"tx-{self.name}")
        await self._start_io()

    async def stop(self) -> None:
        if self._tx_task:
            self._tx_task.cancel()
            await asyncio.gather(self._tx_task, return_exceptions=True)
            self._tx_task = None
        await self._stop_io()

    @abstractmethod
    def reset(self) -> None:
        """Drop the current connection so the device must reconnect."""

    # ----- helpers for subclasses -----------------------------------------
    @abstractmethod
    async def _start_io(self) -> None: ...

    @abstractmethod
    async def _stop_io(self) -> None: ...

    @abstractmethod
    async def _transmit(self, msg: dict[str, Any]) -> None:
        """Send one message. Raise LinkDown on failure."""

    def _emit(self, *event: Any) -> None:
        self._post(event)

    def _diag(self, kind: str, **data: Any) -> None:
        self._record("diag", {"kind": kind, "device": self.name, **data})

    def _on_hello(self, session: Any) -> None:
        if not isinstance(session, str) or not session:
            self._diag("hello_rejected", reason="missing session")
            return
        if self.connected and session != self._session:
            self._set_disconnected("SESSION_CHANGED")
        if not self.connected:
            self._session = session
            self.connected = True
            self._emit("link_connected", self.name, session)

    def _set_disconnected(self, reason: str) -> None:
        if not self.connected:
            return
        self.connected = False
        self._session = None
        self._clear_tx_queue()
        self._emit("link_disconnected", self.name, reason)

    def _clear_tx_queue(self) -> None:
        while not self._txq.empty():
            self._txq.get_nowait()

    def _handle_inbound(self, msg: dict[str, Any]) -> None:
        """Route a validated envelope: hello establishes the session, everything else is forwarded."""
        if msg["t"] == "hello":
            if msg.get("dev") != self.name:
                self._diag("hello_rejected", reason=f"expected device {self.name}, got {msg.get('dev')!r}")
                return
            self._on_hello(msg.get("ses"))
            return
        if not self.connected:
            self._diag("message_before_hello", type=msg["t"])
            return
        self._emit("link_message", self.name, msg)

    async def _tx_worker(self) -> None:
        while True:
            msg = await self._txq.get()
            try:
                await self._transmit(msg)
            except LinkDown as exc:
                self._diag("tx_failed", reason=str(exc), mid=msg.get("mid"))
                self._emit("link_tx_failed", self.name, msg.get("mid"))
            except Exception as exc:  # defensive: never kill the worker
                log.exception("unexpected transmit error")
                self._diag("tx_error", error=repr(exc), mid=msg.get("mid"))
                self._emit("link_tx_failed", self.name, msg.get("mid"))
