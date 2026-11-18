"""Simulated ESP32 B (inspection station). Connects to the gateway over TCP.

Mirrors firmware/esp32_b_inspection behaviour:
  * sends hello, then a heartbeat every second
  * per message: rcpt (delivery) -> ack (acceptance) -> res (completion)
  * duplicate job/cfg identifiers never execute twice; the stored result is replayed
  * verdict computed locally with protocol.rule.evaluate
Fault-injection knobs (for tests): drop_rcpt, drop_ack, inspect_scale.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from production_gateway.protocol import messages as M
from production_gateway.protocol.rule import evaluate
from production_gateway.protocol.tcp_framing import FrameError, LengthPrefixDecoder, encode

log = logging.getLogger("sim.b")


class InspectionStation:
    def __init__(self, *, session: str = "B-SIM", inspect_scale: float = 1.0,
                 drop_rcpt: int = 0, drop_ack: int = 0, drop_all: int = 0,
                 hb_interval_s: float = 1.0) -> None:
        self.session = session
        self.inspect_scale = inspect_scale
        self.drop_rcpt = drop_rcpt
        self.drop_ack = drop_ack
        self.drop_all = drop_all  # silently drop the next N rcpt/ack/res frames (retry tests)
        self.hb_interval_s = hb_interval_s
        self.N: int | None = None
        self.K: int | None = None
        self.insp_ms: int | None = None
        self.busy_jid: str | None = None
        self.records: dict[str, dict[str, Any]] = {}   # id -> {pid, mid, result}
        self.executions: list[str] = []                 # jids actually inspected (for tests)
        self._writer: asyncio.StreamWriter | None = None
        self._mid_n = 0

    # ----- connection --------------------------------------------------
    async def run_forever(self, host: str, port: int) -> None:
        while True:
            try:
                reader, writer = await asyncio.open_connection(host, port)
                await self.session_loop(reader, writer)
            except (OSError, ConnectionError):
                pass
            await asyncio.sleep(1.0)

    async def session_loop(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writer = writer
        self._write({"t": "hello", "dev": "B"})
        heartbeat = asyncio.create_task(self._heartbeat())
        decoder = LengthPrefixDecoder(4096)
        try:
            while True:
                chunk = await reader.read(4096)
                if not chunk:
                    break
                try:
                    frames = decoder.feed(chunk)
                except FrameError:
                    break
                for raw in frames:
                    try:
                        msg = M.decode_json(raw)
                    except M.MessageError:
                        continue
                    self._handle(msg)
        finally:
            heartbeat.cancel()
            self._writer = None
            writer.close()

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(self.hb_interval_s)
            self._write({"t": "hb", "state": "BUSY" if self.busy_jid else "IDLE",
                         "busy_jid": self.busy_jid})

    # ----- output helpers ----------------------------------------------
    def _out(self, msg_type: str, **fields: Any) -> dict[str, Any]:
        self._mid_n += 1
        return {"v": 1, "t": msg_type, "mid": f"B{self._mid_n:06d}", "ses": self.session, **fields}

    def _write(self, msg: dict[str, Any]) -> None:
        if self._writer is None:
            return
        if self.drop_all > 0 and msg.get("t") in ("rcpt", "ack", "res"):
            self.drop_all -= 1
            return
        msg.setdefault("v", 1)
        msg.setdefault("mid", f"B{self._mid_n + 1:06d}")
        if "ses" not in msg:
            msg["ses"] = self.session
        self._writer.write(encode(M.encode_json(msg)))

    def _rcpt(self, ref: str, ident: str | None = None) -> None:
        if self.drop_rcpt > 0:
            self.drop_rcpt -= 1
            log.info("dropping rcpt for %s", ref)
            return
        self._write(self._out("rcpt", ref=ref, id=ident))

    def _ack(self, ref: str, ok: bool, reason: str = "", ident: str | None = None) -> None:
        if self.drop_ack > 0:
            self.drop_ack -= 1
            log.info("dropping ack for %s", ref)
            return
        self._write(self._out("ack", ref=ref, ok=ok, reason=reason, id=ident))

    # ----- dispatch ----------------------------------------------------
    def _handle(self, msg: dict[str, Any]) -> None:
        kind = msg.get("t")
        if kind == "cfg":
            self._on_cfg(msg)
        elif kind == "job":
            self._on_job(msg)
        elif kind == "stat":
            self._on_stat(msg)

    def _on_cfg(self, msg: dict[str, Any]) -> None:
        mid, cid = msg["mid"], msg.get("cid")
        self._rcpt(mid, cid)
        if self.busy_jid:
            self._ack(mid, False, "BUSY", cid)
            return
        n, k, insp = msg.get("N"), msg.get("K"), msg.get("insp_ms")
        if not (isinstance(n, int) and isinstance(k, int) and isinstance(insp, int)
                and n >= 1 and 0 <= k < n and 50 <= insp <= 600_000):
            self._ack(mid, False, "BAD_VALUE", cid)
            self._write(self._out("res", ref=mid, id=cid, applied=False, reason="BAD_VALUE"))
            return
        self._ack(mid, True, "", cid)
        self.N, self.K, self.insp_ms = n, k, insp
        self.records.setdefault(cid, {"pid": None, "mid": mid, "result": None})
        self._write(self._out("res", ref=mid, cid=cid, applied=True, N=n, K=k, insp_ms=insp))

    def _on_job(self, msg: dict[str, Any]) -> None:
        mid, jid, pid = msg["mid"], msg.get("jid"), msg.get("pid")
        self._rcpt(mid, jid)
        record = self.records.get(jid)
        if record is not None:  # duplicate: never execute twice
            if record["pid"] != pid:
                self._ack(mid, False, "IDCONFLICT", jid)
                return
            self._ack(mid, True, "DUPLICATE", jid)
            if record["result"] is not None:
                self._write(self._out("res", ref=record["mid"], jid=jid, pid=pid,
                                      **record["result"]))
            return
        if self.N is None:
            self._ack(mid, False, "NOT_CONFIGURED", jid)
            return
        if self.busy_jid is not None:
            self._ack(mid, False, "BUSY", jid)
            return
        self._ack(mid, True, "", jid)
        self.records[jid] = {"pid": pid, "mid": mid, "result": None}
        self.busy_jid = jid
        asyncio.get_running_loop().create_task(self._inspect(jid, pid, mid))

    async def _inspect(self, jid: str, pid: str, mid: str) -> None:
        await asyncio.sleep(self.insp_ms * self.inspect_scale / 1000)
        ev = evaluate(int(pid[1:]), self.N, self.K)
        result = {"verdict": ev["verdict"], "eval": {k: ev[k] for k in ("num", "N", "K", "rem", "rule")}}
        self.records[jid]["result"] = result
        self.executions.append(jid)
        self.busy_jid = None
        self._write(self._out("res", ref=mid, jid=jid, pid=pid, **result))

    def _on_stat(self, msg: dict[str, Any]) -> None:
        mid, jid = msg["mid"], msg.get("jid")
        self._rcpt(mid, jid)
        self._ack(mid, True, "QUERY", jid)
        record = self.records.get(jid)
        if record is None:
            outcome, extra = "NONE", {}
        elif record["result"] is None:
            outcome, extra = "IN_PROGRESS", {"pid": record["pid"]}
        else:
            outcome = record["result"]["verdict"]
            extra = {"pid": record["pid"], **record["result"]}
        self._write(self._out("res", ref=mid, jid=jid, query=True, outcome=outcome, **extra))
