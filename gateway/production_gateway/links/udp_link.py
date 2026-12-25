"""UDP inspection link for ESP32 B production transport."""

from __future__ import annotations

import asyncio
from typing import Any

from ..protocol.messages import MessageError, decode_json, encode_json
from .base import DeviceLink, LinkDown, Post, Record


class UdpInspectionLink(DeviceLink):
    def __init__(self, name: str, host: str, port: int,
                 post: Post, record: Record) -> None:
        super().__init__(name, post, record)
        self._host = host
        self._port = port
        self._transport: asyncio.DatagramTransport | None = None
        self._peer: tuple[str, int] | None = None

    async def _start_io(self) -> None:
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(
            lambda: _Protocol(self), local_addr=(self._host, self._port)
        )
        self._transport = transport

    async def _stop_io(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None
        self._peer = None
        self._set_disconnected("STOPPED")

    def reset(self) -> None:
        self._peer = None
        self._set_disconnected("RESET")

    async def _transmit(self, msg: dict[str, Any]) -> None:
        if self._transport is None or self._peer is None or not self.connected:
            raise LinkDown(f"device {self.name} has no UDP session")
        try:
            self._transport.sendto(encode_json(msg), self._peer)
            self._emit("link_delivered", self.name, msg.get("mid"))
        except (OSError, MessageError) as exc:
            raise LinkDown(str(exc)) from exc

    def _datagram(self, data: bytes, peer: tuple[str, int]) -> None:
        try:
            msg = decode_json(data)
        except MessageError as exc:
            self._diag("invalid_message", error=str(exc))
            return
        if msg.get("t") == "hello" and msg.get("dev") == self.name:
            self._peer = peer
        self._handle_inbound(msg)


class _Protocol(asyncio.DatagramProtocol):
    def __init__(self, link: UdpInspectionLink) -> None:
        self._link = link

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self._link._datagram(data, addr)

    def error_received(self, exc: Exception) -> None:
        self._link._diag("udp_error", error=str(exc))
