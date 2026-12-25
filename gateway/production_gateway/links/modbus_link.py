"""Modbus TCP inspection link for ESP32 B production transport."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from ..protocol import production_modbus_map as modbus_map
from ..protocol.messages import MessageError, decode_json, encode_json
from .base import DeviceLink, LinkDown, Post, Record


class ModbusInspectionLink(DeviceLink):
    def __init__(self, name: str, host: str, port: int, unit_id: int,
                 post: Post, record: Record) -> None:
        super().__init__(name, post, record)
        self._host = host
        self._port = port
        self._unit_id = unit_id
        self._client = None
        self._heartbeat_task: asyncio.Task | None = None
        self._seq_counter = 0
        self._words_by_mid: dict[str, int] = {}

    async def _start_io(self) -> None:
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())

    def _open(self) -> None:
        from pymodbus.client import ModbusTcpClient

        client = ModbusTcpClient(self._host, port=self._port, timeout=1.0)
        if not client.connect():
            client.close()
            raise ConnectionError(f"Modbus connect to {self._host}:{self._port} failed")
        self._client = client

    async def _stop_io(self) -> None:
        if self._heartbeat_task is not None:
            self._heartbeat_task.cancel()
            await asyncio.gather(self._heartbeat_task, return_exceptions=True)
            self._heartbeat_task = None
        if self._client is not None:
            await asyncio.to_thread(self._client.close)
            self._client = None
        self._set_disconnected("STOPPED")

    def reset(self) -> None:
        self._set_disconnected("RESET")

    def _call(self, method, *args, **kwargs):
        import inspect

        params = inspect.signature(method).parameters
        key = "device_id" if "device_id" in params else "slave"
        return method(*args, **{key: self._unit_id}, **kwargs)

    async def _transmit(self, msg: dict[str, Any]) -> None:
        if self._client is None:
            raise LinkDown("Modbus inspection link is not started")
        mid = str(msg.get("mid", ""))
        try:
            raw = encode_json(msg)
            word = self._words_by_mid.get(mid)
            if word is None:
                self._seq_counter += 1
                word = modbus_map.seq_to_word(self._seq_counter - 1)
                self._words_by_mid[mid] = word
            command_words = modbus_map.bytes_to_words(raw)
            await asyncio.to_thread(self._write_words, modbus_map.CMD_DATA, command_words)
            self._check_response(await asyncio.to_thread(
                self._call, self._client.write_register, modbus_map.CMD_LEN, len(raw)
            ))
            self._check_response(await asyncio.to_thread(
                self._call, self._client.write_register,
                modbus_map.CMD_SEQ, word,
            ))
            self._emit("link_delivered", self.name, mid)

            ack = {
                "v": 1,
                "t": "ack",
                "mid": f"MB-ACK-{mid[-6:]}"[-24:],
                "ref": mid,
                "id": str(msg.get("cid", msg.get("jid", ""))),
                "ok": True,
                "reason": "",
            }
            self._handle_inbound(ack)

            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                rr = await asyncio.to_thread(self._read_words, modbus_map.RSP_SEQ, 2)
                if rr[0] == word:
                    length = rr[1]
                    if not 0 < length <= modbus_map.MAX_FRAME_BYTES:
                        raise LinkDown(f"Modbus response length out of range: {length}")
                    data_words = await asyncio.to_thread(
                        self._read_words, modbus_map.RSP_DATA, (length + 1) // 2
                    )
                    frame = modbus_map.words_to_bytes(data_words, length)
                    try:
                        response = decode_json(frame)
                    except MessageError as exc:
                        self._diag("invalid_message", error=str(exc))
                    else:
                        if response.get("t") == "res":
                            self._handle_inbound(response)
                            self._words_by_mid.pop(mid, None)
                            return
                await asyncio.sleep(0.01)
        except (OSError, ValueError, ConnectionError) as exc:
            raise LinkDown(str(exc)) from exc

    def _check_response(self, response) -> None:
        if response is None or response.isError():
            raise ConnectionError(f"Modbus operation failed: {response}")

    def _write_words(self, address: int, words: list[int]) -> None:
        for offset in range(0, len(words), modbus_map.WRITE_MAX_WORDS):
            part = words[offset:offset + modbus_map.WRITE_MAX_WORDS]
            result = self._call(self._client.write_registers, address + offset, part)
            self._check_response(result)

    def _read_words(self, address: int, count: int) -> list[int]:
        words: list[int] = []
        for offset in range(0, count, modbus_map.READ_MAX_WORDS):
            size = min(modbus_map.READ_MAX_WORDS, count - offset)
            result = self._call(self._client.read_holding_registers, address + offset, count=size)
            self._check_response(result)
            words.extend(result.registers)
        return words

    async def _heartbeat_loop(self) -> None:
        while True:
            await asyncio.sleep(1)
            if self._client is None:
                try:
                    await asyncio.to_thread(self._open)
                except (OSError, ConnectionError, ValueError) as exc:
                    self._diag("modbus_reconnect_failed", error=str(exc))
                    continue
                self._on_hello("MB-MODBUS-01")
            try:
                await asyncio.to_thread(self._read_words, modbus_map.RSP_SEQ, 1)
            except (OSError, ConnectionError, ValueError) as exc:
                self._diag("modbus_poll_failed", error=str(exc))
                client = self._client
                self._client = None
                self._set_disconnected("POLL_FAILED")
                if client is not None:
                    await asyncio.to_thread(client.close)
                continue
            self._handle_inbound({
                "v": 1, "t": "hb", "mid": "MB-HB",
                "ses": "MB-MODBUS-01",
            })
