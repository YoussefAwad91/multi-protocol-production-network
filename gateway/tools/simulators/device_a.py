"""Simulated ESP32 A (production station). The gateway connects to it over a byte stream
(the USB serial link is emulated by TCP in simulation mode).

Mirrors firmware/esp32_a_production behaviour:
  * SLIP framing, ATR records, link ACK per valid control frame, bounded link retries
  * JSON envelopes with mid; duplicate mids are suppressed
  * RUN / PAUSE / STOP commands, acknowledged and completed (ack, res)
  * one part per cycle; the next part waits until the current one is accepted;
    QUEUE_FULL holds the same part and retries (backpressure)
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from typing import Any

from production_gateway.protocol import atr, messages as M, slip
from production_gateway.protocol.identifiers import format_id

log = logging.getLogger("sim.a")


class ProductionStation:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *,
                 session: str = "A-SIM", cycle_scale: float = 1.0, link_ack_ms: int = 200,
                 link_retries: int = 3, part_ack_timeout_s: float = 1.0) -> None:
        self.reader = reader
        self.writer = writer
        self.session = session
        self.cycle_scale = cycle_scale
        self.link_ack_s = link_ack_ms / 1000
        self.link_retries = link_retries
        self.part_ack_timeout_s = part_ack_timeout_s
        self.state = "IDLE"
        self.target = 0
        self.cycle_ms = 0
        self.pid_base = 0
        self.index = 0
        self.parts_sent: list[str] = []
        self._tx_seq = 0
        self._tx_lock = asyncio.Lock()
        self._link_waiters: dict[int, asyncio.Future] = {}
        self._app_acks: asyncio.Queue = asyncio.Queue()
        self._seen: deque[str] = deque(maxlen=64)
        self._mid_n = 0
        self._producer: asyncio.Task | None = None

    def _next_mid(self) -> str:
        self._mid_n += 1
        return f"A{self._mid_n:06d}"

    async def serve(self) -> None:
        heartbeat = asyncio.create_task(self._heartbeat())
        self._queue_send({"v": 1, "t": "hello", "dev": "A", "ses": self.session, "mid": self._next_mid()})
        decoder = slip.SlipDecoder(512)
        try:
            while True:
                chunk = await self.reader.read(256)
                if not chunk:
                    break
                for frame in decoder.feed(chunk):
                    await self._on_frame(frame)
        finally:
            heartbeat.cancel()
            if self._producer:
                self._producer.cancel()
            self.writer.close()

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            self._queue_send({"v": 1, "t": "hb", "ses": self.session, "mid": self._next_mid(),
                              "state": self.state, "next": self.index})

    def _queue_send(self, msg: dict[str, Any]) -> None:
        asyncio.get_running_loop().create_task(self._send_json(msg))

    async def _send_json(self, msg: dict[str, Any]) -> bool:
        async with self._tx_lock:
            self._tx_seq = (self._tx_seq + 1) & 0xFFFFFFFF
            seq = self._tx_seq
            frame = slip.encode(atr.encode(atr.TEST_ID_CONTROL, seq, M.encode_json(msg)))
            waiter = asyncio.get_running_loop().create_future()
            self._link_waiters[seq] = waiter
            try:
                for _ in range(self.link_retries + 1):
                    self.writer.write(frame)
                    await self.writer.drain()
                    done, _ = await asyncio.wait({waiter}, timeout=self.link_ack_s)
                    if done:
                        return True
                log.warning("no link ACK for seq %d", seq)
                return False
            finally:
                self._link_waiters.pop(seq, None)

    async def _on_frame(self, frame: bytes) -> None:
        try:
            record = atr.decode(frame)
        except atr.AtrError:
            return
        if record.test_id == atr.TEST_ID_LINK_ACK:
            waiter = self._link_waiters.get(record.seq)
            if waiter and not waiter.done():
                waiter.set_result(True)
            return
        self.writer.write(slip.encode(atr.encode(atr.TEST_ID_LINK_ACK, record.seq, b"")))
        try:
            msg = M.decode_json(record.payload)
        except M.MessageError:
            return
        mid = msg.get("mid")
        if mid in self._seen:
            return
        self._seen.append(mid)
        if msg.get("t") == "cmd":
            self._on_cmd(msg)
        elif msg.get("t") == "ack":
            await self._app_acks.put(msg)

    # ----- commands ----------------------------------------------------
    def _on_cmd(self, msg: dict[str, Any]) -> None:
        op, cid, mid = msg.get("op"), msg.get("cid"), msg["mid"]
        if op == "RUN":
            self.target = int(msg["target"])
            self.cycle_ms = int(msg["cycle_ms"])
            self.pid_base = int(msg["pid_base"])
            self.index = int(msg["next_index"])
            self.state = "RUNNING"
            if self._producer is None or self._producer.done():
                self._producer = asyncio.get_running_loop().create_task(self._produce())
        elif op == "PAUSE":
            self.state = "PAUSED"
        elif op == "STOP":
            self.state = "IDLE"
        else:
            self._queue_send({"v": 1, "t": "ack", "mid": self._next_mid(), "ref": mid, "ok": False,
                              "reason": "BAD_OP", "ses": self.session})
            return
        self._queue_send({"v": 1, "t": "ack", "mid": self._next_mid(), "ref": mid, "ok": True,
                          "reason": "", "ses": self.session})
        self._queue_send({"v": 1, "t": "res", "mid": self._next_mid(), "ref": mid, "cid": cid,
                          "applied": True, "ses": self.session})

    async def _produce(self) -> None:
        while self.state == "RUNNING" and self.index < self.target:
            await asyncio.sleep(self.cycle_ms * self.cycle_scale / 1000)
            if self.state != "RUNNING":
                break
            pid = format_id("P", self.pid_base + self.index)
            mid = self._next_mid()
            part = {"v": 1, "t": "part", "mid": mid, "pid": pid, "ses": self.session}
            while True:
                await self._send_json(part)
                try:
                    ack = await asyncio.wait_for(self._app_acks.get(), self.part_ack_timeout_s)
                except asyncio.TimeoutError:
                    continue
                if ack.get("ref") != mid:
                    continue
                if ack.get("ok") is True:
                    break
                if ack.get("reason") == "QUEUE_FULL":
                    await asyncio.sleep(0.25)
                    continue
                break
            self.parts_sent.append(pid)
            self.index += 1
        if self.index >= self.target and self.state == "RUNNING":
            self.state = "IDLE"
