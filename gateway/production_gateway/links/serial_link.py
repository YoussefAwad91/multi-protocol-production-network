"""Serial link to ESP32 A: SLIP framing + ATR records + link-level acknowledgement.

Reliability layers:
  1. Link level (this module): every control frame carries a per-link sequence
     number. The receiver answers each valid frame with a link ACK (test_id 0xFFFF,
     same seq). The sender retransmits after `link_ack_timeout_ms`, up to
     `link_max_retries` times. A link ACK is the DELIVERY event.
  2. Application level (ReliableChannel): the JSON envelope's `mid` is used for
     acceptance and completion, and duplicates are suppressed by `mid`.

Transports (`ByteStream`):
  * PySerialStream  real USB-UART port (pyserial, thread-based reads)
  * TcpByteStream   connection to a simulator that stands in for ESP32 A
"""

from __future__ import annotations

import asyncio
import inspect
import threading
from abc import ABC, abstractmethod
from collections import deque
from typing import Any, Callable

from ..protocol import atr, messages, slip
from .base import DeviceLink, LinkDown, Post, Record


class ByteStream(ABC):
    @abstractmethod
    async def read(self) -> bytes:
        """Return the next chunk; b'' means end of stream."""

    @abstractmethod
    async def write(self, data: bytes) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...


class PySerialStream(ByteStream):
    """USB-UART port via pyserial. Reads happen in a thread and are handed to asyncio."""

    def __init__(self, port: str, baud: int) -> None:
        import serial  # imported lazily so tests run without pyserial installed

        self._serial_mod = serial
        self._loop = asyncio.get_running_loop()
        self._ser = serial.Serial(port, baud, timeout=0.1)
        self._rx: asyncio.Queue[bytes] = asyncio.Queue()
        self._stop = threading.Event()
        self._wlock = threading.Lock()
        self._thread = threading.Thread(target=self._reader, name=f"serial-{port}", daemon=True)
        self._thread.start()

    def _reader(self) -> None:
        while not self._stop.is_set():
            try:
                data = self._ser.read(256)
            except Exception:  # port unplugged or closed
                self._post(b"")
                return
            if data:
                self._post(data)

    def _post(self, data: bytes) -> None:
        try:
            self._loop.call_soon_threadsafe(self._rx.put_nowait, data)
        except RuntimeError:  # event loop already closed
            pass

    async def read(self) -> bytes:
        return await self._rx.get()

    async def write(self, data: bytes) -> None:
        await asyncio.to_thread(self._write_sync, data)

    def _write_sync(self, data: bytes) -> None:
        with self._wlock:
            self._ser.write(data)
            self._ser.flush()

    async def close(self) -> None:
        self._stop.set()
        await asyncio.to_thread(self._close_port)

    def _close_port(self) -> None:
        try:
            self._ser.close()
        except Exception:
            pass


class TcpByteStream(ByteStream):
    """Byte stream over a TCP connection (used to connect to the ESP32 A simulator)."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader = reader
        self._writer = writer

    async def read(self) -> bytes:
        try:
            return await self._reader.read(256)
        except (ConnectionError, OSError):
            return b""

    async def write(self, data: bytes) -> None:
        try:
            self._writer.write(data)
            await self._writer.drain()
        except (ConnectionError, OSError) as exc:
            raise LinkDown(str(exc)) from exc

    async def close(self) -> None:
        self._writer.close()
        try:
            await self._writer.wait_closed()
        except (ConnectionError, OSError):
            pass


StreamFactory = Callable[[], Any]  # returns ByteStream or an awaitable resolving to one


class SerialLink(DeviceLink):
    def __init__(self, name: str, factory: StreamFactory, *, ack_timeout_s: float,
                 max_retries: int, reopen_interval_s: float, max_frame: int,
                 post: Post, record: Record) -> None:
        super().__init__(name, post, record)
        self._factory = factory
        self._ack_timeout_s = ack_timeout_s
        self._max_retries = max_retries
        self._reopen_s = reopen_interval_s
        self._max_frame = max_frame
        self._run_task: asyncio.Task | None = None
        self._stream: ByteStream | None = None
        self._tx_seq = 0
        self._ack_waiters: dict[int, asyncio.Future] = {}
        self._seen_mids: deque[str] = deque(maxlen=64)

    async def _start_io(self) -> None:
        self._run_task = asyncio.create_task(self._run_loop(), name=f"serial-{self.name}")

    async def _stop_io(self) -> None:
        if self._run_task:
            self._run_task.cancel()
            await asyncio.gather(self._run_task, return_exceptions=True)

    def reset(self) -> None:
        if self._run_task and not self._run_task.done():
            self._run_task.cancel()
        self._run_task = asyncio.create_task(self._run_loop(), name=f"serial-{self.name}")

    # ----- connection loop -------------------------------------------------
    async def _open(self) -> ByteStream:
        result = self._factory()
        if inspect.isawaitable(result):
            result = await result
        return result

    async def _run_loop(self) -> None:
        while True:
            stream: ByteStream | None = None
            try:
                stream = await self._open()
                self._stream = stream
                decoder = slip.SlipDecoder(self._max_frame)
                while True:
                    chunk = await stream.read()
                    if not chunk:
                        break
                    for frame in decoder.feed(chunk):
                        self._record("serial_raw", {"device": self.name, "dir": "rx",
                                                    "hex": frame.hex()})
                        await self._on_frame(frame, stream)
                    if decoder.malformed:
                        self._diag("slip_malformed", count=decoder.malformed)
                        decoder.malformed = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._diag("port_error", error=str(exc))
            finally:
                self._stream = None
                self._fail_waiters()
                self._set_disconnected("PORT_CLOSED")
                if stream is not None:
                    try:
                        await stream.close()
                    except Exception:
                        pass
            await asyncio.sleep(self._reopen_s)

    def _fail_waiters(self) -> None:
        for fut in self._ack_waiters.values():
            if not fut.done():
                fut.set_result(False)
        self._ack_waiters.clear()

    # ----- receive ----------------------------------------------------------
    async def _on_frame(self, frame: bytes, stream: ByteStream) -> None:
        try:
            record = atr.decode(frame)
        except atr.AtrError as exc:
            self._diag("atr_rejected", error=str(exc))
            return
        if record.test_id == atr.TEST_ID_LINK_ACK:
            fut = self._ack_waiters.get(record.seq)
            if fut is not None and not fut.done():
                fut.set_result(True)
            return
        if record.test_id != atr.TEST_ID_CONTROL:
            self._diag("unknown_test_id", test_id=record.test_id)
            return
        # Link-level ACK for every valid control frame, including duplicates.
        try:
            await stream.write(slip.encode(atr.encode(atr.TEST_ID_LINK_ACK, record.seq, b"")))
        except LinkDown as exc:
            self._diag("link_ack_failed", error=str(exc))
            return
        try:
            msg = messages.decode_json(record.payload)
        except messages.MessageError as exc:
            self._diag("invalid_message", error=str(exc))
            return
        mid = msg.get("mid")
        is_part = msg.get("t") == "part"
        if isinstance(mid, str) and not is_part:
            if mid in self._seen_mids:
                self._diag("duplicate_frame_suppressed", mid=mid)
                return
            self._seen_mids.append(mid)
        self._record("serial_raw", {"device": self.name, "dir": "rx-msg", "msg": msg})
        self._handle_inbound(msg)

    # ----- transmit ---------------------------------------------------------
    async def _transmit(self, msg: dict[str, Any]) -> None:
        stream = self._stream
        if stream is None or not self.connected:
            raise LinkDown(f"device {self.name} has no serial session")
        self._tx_seq = (self._tx_seq + 1) & 0xFFFFFFFF
        seq = self._tx_seq
        frame = slip.encode(atr.encode(atr.TEST_ID_CONTROL, seq, messages.encode_json(msg)))
        waiter = asyncio.get_running_loop().create_future()
        self._ack_waiters[seq] = waiter
        self._record("serial_raw", {"device": self.name, "dir": "tx", "seq": seq,
                                    "hex": frame.hex(), "mid": msg.get("mid")})
        try:
            for attempt in range(self._max_retries + 1):
                await stream.write(frame)
                done, _ = await asyncio.wait({waiter}, timeout=self._ack_timeout_s)
                if done and waiter.result():
                    self._emit("link_delivered", self.name, msg.get("mid"))
                    return
                if done:  # woken with False: connection lost
                    break
                if attempt < self._max_retries:
                    self._diag("link_ack_timeout", seq=seq, attempt=attempt + 1)
            raise LinkDown(f"no link ACK for seq {seq}")
        finally:
            self._ack_waiters.pop(seq, None)
