"""Custom TCP link to ESP32 B (gateway is the TCP server).

Wire format: [uint32 big-endian length][UTF-8 JSON]. See protocol/tcp_framing.py.
Connection rules:
  * The first valid frame on a connection must be a "hello" for this device.
  * A second connection replaces the first (the old one is closed and reported).
  * An oversized declared length closes the connection (stream cannot be resynchronised).
  * A zero-length or malformed JSON frame is logged and discarded; the connection stays open.
"""

from __future__ import annotations

import asyncio
from typing import Any

from ..protocol import tcp_framing
from ..protocol.messages import MessageError, decode_json, encode_json
from ..protocol.tcp_framing import FrameError, LengthPrefixDecoder
from .base import DeviceLink, LinkDown, Post, Record


class TcpInspectionLink(DeviceLink):
    def __init__(self, name: str, host: str, port: int, max_frame: int,
                 post: Post, record: Record) -> None:
        super().__init__(name, post, record)
        self._host = host
        self._port = port
        self._max_frame = max_frame
        self._server: asyncio.base_events.Server | None = None
        self._writer: asyncio.StreamWriter | None = None

    @property
    def port(self) -> int:
        """Actual bound port (useful when configured with port 0 in tests)."""
        if self._server and self._server.sockets:
            return self._server.sockets[0].getsockname()[1]
        return self._port

    async def _start_io(self) -> None:
        self._server = await asyncio.start_server(self._on_client, self._host, self._port)

    async def _stop_io(self) -> None:
        if self._writer is not None:
            self._writer.close()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    def reset(self) -> None:
        if self._writer is not None:
            self._writer.close()

    async def _on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._writer is not None:
            self._diag("connection_replaced")
            self._set_disconnected("REPLACED")
            self._writer.close()
        self._writer = writer
        decoder = LengthPrefixDecoder(self._max_frame)
        reason = "PEER_CLOSED"
        try:
            while self._writer is writer:
                chunk = await reader.read(4096)
                if not chunk:
                    break
                try:
                    frames = decoder.feed(chunk)
                except FrameError as exc:
                    reason = "FRAMING_ERROR"
                    self._diag("framing_error", error=str(exc))
                    break
                for raw in frames:
                    try:
                        msg = decode_json(raw)
                    except MessageError as exc:
                        self._diag("invalid_message", error=str(exc))
                        continue
                    self._handle_inbound(msg)
        except (ConnectionError, OSError) as exc:
            reason = "SOCKET_ERROR"
            self._diag("socket_error", error=str(exc))
        finally:
            if self._writer is writer:
                self._writer = None
                self._set_disconnected(reason)
            writer.close()

    async def _transmit(self, msg: dict[str, Any]) -> None:
        writer = self._writer
        if writer is None or not self.connected:
            raise LinkDown(f"device {self.name} has no TCP session")
        try:
            writer.write(tcp_framing.encode(encode_json(msg), self._max_frame))
            await writer.drain()
        except (ConnectionError, OSError, FrameError) as exc:
            raise LinkDown(str(exc)) from exc
