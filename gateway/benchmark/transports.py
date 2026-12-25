"""Transport adapters. Common interface:

    open(); send(frame); recv(timeout_s) -> bytes | None; reset(); close()

Verified in the sandbox: TcpAdapter, UdpAdapter (against the loopback echo server).
NOT verified here (needs hardware, broker or library): SlipSerialAdapter.
MQTT and Modbus adapters are in mqtt_modbus.py (written, NOT run: libraries not installable in the sandbox).
"""

from __future__ import annotations

import select
import socket
import time

from production_gateway.protocol import slip

from . import record


class TcpAdapter:
    """Self-delimiting ATR over TCP: read 8-byte header, then payload + CRC."""

    def __init__(self, host: str, port: int) -> None:
        self.host, self.port = host, port
        self.sock: socket.socket | None = None
        self._buf = bytearray()

    def open(self) -> None:
        self.sock = socket.create_connection((self.host, self.port), timeout=5)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._buf.clear()

    def send(self, frame: bytes) -> None:
        self.sock.sendall(frame)

    def _fill(self, need: int, deadline: float) -> bool:
        while len(self._buf) < need:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                return False
            ready, _, _ = select.select([self.sock], [], [], remaining)
            if not ready:
                return False
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("peer closed")
            self._buf.extend(chunk)
        return True

    def recv(self, timeout_s: float) -> bytes | None:
        deadline = time.perf_counter() + timeout_s
        if not self._fill(record.HEADER_LEN, deadline):
            return None
        plen = int.from_bytes(self._buf[6:8], "big")
        total = record.frame_length(plen)
        if not self._fill(total, deadline):
            return None
        frame = bytes(self._buf[:total])
        del self._buf[:total]
        return frame

    def reset(self) -> None:
        self.close()
        self.open()

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None
            self._buf.clear()


class UdpAdapter:
    """One ATR per datagram. Datagram loss is reported as missing messages."""

    def __init__(self, host: str, port: int) -> None:
        self.addr = (host, port)
        self.sock: socket.socket | None = None

    def open(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.connect(self.addr)

    def send(self, frame: bytes) -> None:
        self.sock.send(frame)

    def recv(self, timeout_s: float) -> bytes | None:
        ready, _, _ = select.select([self.sock], [], [], max(timeout_s, 0))
        if not ready:
            return None
        return self.sock.recv(4096)

    def reset(self) -> None:
        self.close()
        self.open()

    def close(self) -> None:
        if self.sock is not None:
            self.sock.close()
            self.sock = None


class SlipSerialAdapter:
    """USB serial to ESP32 A: ATR records inside SLIP frames. NOT VERIFIED in sandbox."""

    def __init__(self, port: str, baud: int) -> None:
        self.port, self.baud = port, baud
        self.ser = None
        self._dec = slip.SlipDecoder()
        self._frames: list[bytes] = []

    def open(self) -> None:
        import serial  # pyserial
        self.ser = serial.Serial(self.port, self.baud, timeout=0)
        self._dec = slip.SlipDecoder()
        self._frames.clear()

    def send(self, frame: bytes) -> None:
        self.ser.write(slip.encode(frame))

    def recv(self, timeout_s: float) -> bytes | None:
        deadline = time.perf_counter() + timeout_s
        while not self._frames:
            data = self.ser.read(self.ser.in_waiting or 1)
            if data:
                self._frames.extend(self._dec.feed(data))
            elif time.perf_counter() >= deadline:
                return None
            else:
                time.sleep(0.0005)
        return self._frames.pop(0)

    def reset(self) -> None:
        self.close()
        self.open()

    def close(self) -> None:
        if self.ser is not None:
            self.ser.close()
            self.ser = None
