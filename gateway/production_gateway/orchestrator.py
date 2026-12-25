"""Orchestrator: the single owner of system state.

Every input (device messages, link events, timers, operator commands) enters one
asyncio queue and is handled one at a time. Therefore state transitions cannot
interleave and no locks are needed. Handlers never block on a device: sending
only enqueues, and waiting is done by the reliability timers in `tick`.

Command semantics (all acknowledged, all with a completion result):
    cfg   -> ESP32 B: apply N, K, inspection time               completion: res.applied
    job   -> ESP32 B: inspect one part                          completion: res.verdict
    stat  -> ESP32 B: report outcome of a job after a reconnect completion: res.outcome
    cmd   -> ESP32 A: RUN / PAUSE / STOP                        completion: res.applied
"""

from __future__ import annotations

import asyncio
import logging
import time
import traceback
from dataclasses import dataclass
from typing import Any, Callable

from .core.batch import Batch, BatchParams, Job, Part, ValidationError
from .core.config import GatewayConfig
from .core.counters import IdAllocator
from .core.events import EventBus, wall_clock
from .core.queue import InspectionQueue
from .core.reliability import Outcome, Pending, ReliableChannel
from .core.state import SystemState, check_transition
from .links.base import DeviceLink, LinkDown
from .protocol import messages as M
from .protocol.identifiers import IdError, MessageIds, format_id, parse_id
from .protocol.rule import check_evidence
from .storage import Storage

log = logging.getLogger(__name__)


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass
class DeviceStatus:
    name: str
    connected: bool = False
    session: str | None = None
    last_hb: float | None = None
    hb_state: str | None = None


_METRIC_KEYS = ("messages", "sent", "retries", "acked", "refused", "delivered",
                "completed", "duplicates", "stale", "invalid", "failed")


class Orchestrator:
    def __init__(self, cfg: GatewayConfig, counters: IdAllocator,
                 links: dict[str, DeviceLink], bus: EventBus, storage: Storage,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.cfg = cfg
        self.counters = counters
        self.links = links
        self.bus = bus
        self.storage = storage
        self.clock = clock
        self.inbox: asyncio.Queue[tuple] = asyncio.Queue()
        self.mids = MessageIds()
        self.state = SystemState.IDLE
        self.pause_reason: str | None = None
        self.fault: dict[str, Any] | None = None
        self.batch: Batch | None = None
        self.queue = InspectionQueue(cfg.queue.capacity)
        self.parts: dict[str, Part] = {}
        self.inflight: Job | None = None
        self.last_report: dict[str, Any] | None = None
        self.pump_after: float | None = None
        self.devices = {"A": DeviceStatus("A"), "B": DeviceStatus("B")}
        self.channels = {"A": ReliableChannel("A"), "B": ReliableChannel("B")}
        self.metrics = {k: 0 for k in _METRIC_KEYS}
        self._backpressure = False
        self._last_metrics = clock()
        self._metrics_prev = dict(self.metrics)
        self.transport_manager = None
        self.current_transport = cfg.network.b_transport
        self.pending_transport: str | None = None

    # =====================================================================
    # Entry points
    # =====================================================================
    def post(self, event: tuple) -> None:
        self.inbox.put_nowait(event)

    def set_transport_manager(self, manager: Any) -> None:
        self.transport_manager = manager
        self.current_transport = manager.current

    async def call(self, op: str, params: dict[str, Any] | None = None) -> Any:
        """Operator API entry point. Waits for the orchestrator to process the request."""
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self.post(("api", op, params or {}, future))
        return await asyncio.wait_for(future, timeout=10)

    async def run(self) -> None:
        tick = self.cfg.timing.tick_ms / 1000
        while True:
            try:
                event = await asyncio.wait_for(self.inbox.get(), timeout=tick)
            except asyncio.TimeoutError:
                event = None
            try:
                if event is not None:
                    await self._dispatch(event)
                await self._tick()
            except Exception:  # one bad event must never stop the coordinator
                log.exception("orchestrator error")
                self._diag("orchestrator_error", trace=traceback.format_exc())

    async def _dispatch(self, event: tuple) -> None:
        kind = event[0]
        if kind == "link_connected":
            await self._on_link_connected(event[1], event[2])
        elif kind == "link_disconnected":
            await self._on_link_disconnected(event[1], event[2])
        elif kind == "link_message":
            await self._on_link_message(event[1], event[2])
        elif kind == "link_delivered":
            self._on_delivered(event[1], event[2])
        elif kind == "link_tx_failed":
            self._diag("tx_failed_event", device=event[1], mid=event[2])
        elif kind == "api":
            _, op, params, future = event
            await self._run_api(op, params, future)
        else:
            self._diag("unknown_event", event=str(kind))

    async def _run_api(self, op: str, params: dict[str, Any], future: asyncio.Future) -> None:
        handlers: dict[str, Callable[[dict[str, Any]], Any]] = {
            "start": self._api_start, "pause": self._api_pause,
            "resume": self._api_resume, "stop": self._api_stop,
            "status": self._api_status, "transport": self._api_transport,
        }
        handler = handlers.get(op)
        try:
            if handler is None:
                raise ApiError(404, "UNKNOWN_OPERATION", f"unknown operation {op}")
            result = await handler(params)
            if not future.done():
                future.set_result(result)
        except ApiError as exc:
            if not future.done():
                future.set_exception(exc)

    # =====================================================================
    # Link events
    # =====================================================================
    async def _on_link_connected(self, dev: str, session: str) -> None:
        status = self.devices[dev]
        status.connected = True
        status.session = session
        status.last_hb = self.clock()
        status.hb_state = None
        self.bus.publish("device.status", self._device_view(dev))
        self._diag("link_up", device=dev, session=session)
        b = self.batch
        if b is None:
            return
        if b.closing:
            await self._begin_resync(run=False)
        elif self.state is SystemState.PAUSED and self.pause_reason == "disconnect":
            if self.devices["A"].connected and self.devices["B"].connected:
                await self._begin_resync(run=True)
        elif self.state is SystemState.PAUSED and self.pause_reason == "operator" and dev == "B":
            await self._begin_resync(run=False)
        # In Fault, recovery waits for an explicit operator Resume.

    async def _on_link_disconnected(self, dev: str, reason: str) -> None:
        status = self.devices[dev]
        if not status.connected:
            return
        status.connected = False
        status.session = None
        self.bus.publish("device.status", self._device_view(dev))
        dropped = self.channels[dev].drop_all()
        self._diag("link_down", device=dev, reason=reason,
                   dropped=[p.kind for p in dropped])
        if dev == "B" and any(p.kind == "transport" for p in dropped):
            self.pending_transport = None
            self.bus.publish("transport.switch_failed", {
                "transport": self.current_transport,
                "reason": "device disconnected before confirmation",
            })
        if self.inflight is not None and dev == "B":
            self.inflight.state = "UNKNOWN"
        b = self.batch
        if b is None:
            return
        b.sync_pending.clear()
        b.resync_active = False
        if self.state is SystemState.RUNNING:
            self.pause_reason = "disconnect"
            self._set_state(SystemState.PAUSED)
            await self._try_send_a("PAUSE", "pause")
        if b.closing and dev == "B" and self.inflight is not None:
            await self._finalize("STOPPED")

    async def _on_link_message(self, dev: str, msg: dict[str, Any]) -> None:
        self.metrics["messages"] += 1
        self._comm("rx", dev, msg)
        kind = msg["t"]
        if kind == "hb":
            self._on_heartbeat(dev, msg)
        elif kind == "part" and dev == "A":
            await self._on_part(msg)
        elif kind == "rcpt":
            self._on_rcpt(dev, msg)
        elif kind == "ack":
            await self._on_ack(dev, msg)
        elif kind == "res":
            await self._on_res(dev, msg)
        else:
            self._diag("unexpected_message", device=dev, type=kind)

    def _on_delivered(self, dev: str, mid: str) -> None:
        outcome = self.channels[dev].on_delivered(mid, self.clock())
        if outcome.kind == "delivered":
            self.metrics["delivered"] += 1
            self._publish_pending_stage(outcome.pending, "delivered")

    def _on_rcpt(self, dev: str, msg: dict[str, Any]) -> None:
        outcome = self.channels[dev].on_delivered(msg.get("ref"), self.clock())
        if outcome.kind == "delivered":
            self.metrics["delivered"] += 1
            self._publish_pending_stage(outcome.pending, "delivered")
        elif outcome.kind == "unknown":
            self.metrics["duplicates"] += 1
            self._diag("unmatched_rcpt", device=dev, ref=msg.get("ref"))

    async def _on_ack(self, dev: str, msg: dict[str, Any]) -> None:
        ok = msg.get("ok") is True
        reason = str(msg.get("reason", ""))
        outcome = self.channels[dev].on_accepted(msg.get("ref"), ok, reason, self.clock())
        if outcome.kind == "accepted":
            self.metrics["acked"] += 1
            self._publish_pending_stage(outcome.pending, "accepted")
        elif outcome.kind == "refused":
            self.metrics["refused"] += 1
            await self._on_refused(dev, outcome.pending, reason)
        elif outcome.kind == "unknown":
            self.metrics["duplicates"] += 1
            self._diag("unmatched_ack", device=dev, ref=msg.get("ref"))

    async def _on_res(self, dev: str, msg: dict[str, Any]) -> None:
        if dev == "B" and msg.get("ses") != self.devices["B"].session:
            self.metrics["stale"] += 1
            self._diag("stale_result_session", device=dev, ses=msg.get("ses"))
            return
        outcome = self.channels[dev].on_completed(msg.get("ref"))
        if outcome.kind == "unknown" and msg.get("jid") and not msg.get("query"):
            # Result of a job re-adopted after reconnect: match by job id.
            outcome = self.channels[dev].pop_by_context("job", "jid", msg.get("jid"))
        if outcome.kind != "completed":
            self.metrics["duplicates"] += 1
            self._diag("unmatched_result", device=dev, ref=msg.get("ref"), jid=msg.get("jid"))
            return
        await self._on_completed(dev, outcome.pending, msg)

    def _on_heartbeat(self, dev: str, msg: dict[str, Any]) -> None:
        status = self.devices[dev]
        status.last_hb = self.clock()
        if msg.get("ses") != status.session:
            self._diag("heartbeat_session_mismatch", device=dev)
            return
        status.hb_state = msg.get("state")
        self.bus.publish("device.heartbeat", self._device_view(dev))

    # =====================================================================
    # Part production (device A)
    # =====================================================================
    async def _on_part(self, msg: dict[str, Any]) -> None:
        mid = msg.get("mid")
        pid = msg.get("pid")
        b = self.batch

        def reply(ok: bool, reason: str = "") -> None:
            try:
                self.links["A"].send_message(M.build("ack", mid=self.mids.next(), ref=mid, ok=ok, reason=reason, pid=pid))
            except LinkDown:
                self._diag("part_ack_not_sent", pid=pid)

        if b is None or b.closing:
            reply(False, "NOT_RUNNING")
            return
        try:
            prefix, number = parse_id(pid)
        except IdError:
            self.metrics["invalid"] += 1
            self._diag("invalid_part_id", pid=pid)
            reply(False, "BAD_ID")
            return
        if prefix != "P" or not b.pid_in_range(number):
            self.metrics["invalid"] += 1
            reply(False, "OUT_OF_RANGE")
            return
        if pid in self.parts:
            self.metrics["duplicates"] += 1
            reply(True, "DUPLICATE")
            return
        if self.queue.is_full:
            if not self._backpressure:
                self._backpressure = True
                self.bus.publish("backpressure", {"active": True, "capacity": self.queue.capacity})
            reply(False, "QUEUE_FULL")
            return
        if self._backpressure:
            self._backpressure = False
            self.bus.publish("backpressure", {"active": False, "capacity": self.queue.capacity})
        part = Part(pid=pid)
        self.parts[pid] = part
        self.queue.push(part)
        b.produced += 1
        reply(True)
        self.bus.publish("part.produced", {"pid": pid, "index": b.produced})
        self._publish_queue()
        await self._pump()

    # =====================================================================
    # Dispatch and completion (device B)
    # =====================================================================
    async def _pump(self) -> None:
        b = self.batch
        if (b is None or b.closing or self.state is not SystemState.RUNNING
                or self.inflight is not None or not self._b_ready()):
            return
        part = self.queue.next_queued()
        if part is None:
            return
        jid = format_id("J", self.counters.allocate("J"))
        job = Job(jid=jid, pid=part.pid)
        self.inflight = job
        part.status = "DISPATCHED"
        part.jid = jid
        completion_ms = b.params.insp_ms + self.cfg.reliability.completion_margin_ms
        try:
            await self._send("B", "job", "job", {"jid": jid, "pid": part.pid},
                             completion_ms=completion_ms, context={"jid": jid, "pid": part.pid})
        except LinkDown:
            self.inflight = None
            part.status = "QUEUED"
            part.jid = None
            return
        self.bus.publish("job.sent", {"jid": jid, "pid": part.pid})
        self._publish_queue()

    def _b_ready(self) -> bool:
        b = self.batch
        return (b is not None and self.devices["B"].connected
                and b.b_cfg_session is not None
                and b.b_cfg_session == self.devices["B"].session)

    async def _on_completed(self, dev: str, pending: Pending, msg: dict[str, Any]) -> None:
        self.metrics["completed"] += 1
        if pending.kind == "transport":
            target = pending.context["transport"]
            if msg.get("applied") is not True or msg.get("transport") != target:
                self.pending_transport = None
                self.bus.publish("transport.switch_failed", {
                    "transport": target,
                    "reason": "ESP32 B did not confirm the requested transport",
                })
                return
            if self.transport_manager is None:
                self.pending_transport = None
                self.bus.publish("transport.switch_failed", {
                    "transport": target, "reason": "runtime transport manager is unavailable",
                })
                return
            asyncio.create_task(self._finish_transport_switch(
                target, pending.context.get("modbus_host")
            ))
            return
        b = self.batch
        if pending.kind == "job":
            await self._on_job_result(pending, msg)
            return
        if b is None:
            return
        if pending.kind == "cfg":
            if msg.get("applied") is True:
                b.b_cfg_session = self.devices["B"].session
                self.bus.publish("config.applied", {"device": "B", **b.params.as_dict()})
                await self._sync_done("B_CFG")
            else:
                await self._enter_fault("CFG_REJECTED", str(msg.get("reason", "")))
        elif pending.kind == "run":
            if msg.get("applied") is True:
                await self._sync_done("A_RUN")
            else:
                await self._enter_fault("CMD_REJECTED", f"RUN: {msg.get('reason', '')}")
        elif pending.kind == "pause":
            if msg.get("applied") is True:
                await self._sync_done("A_PAUSE")
            else:
                await self._enter_fault("CMD_REJECTED", f"PAUSE: {msg.get('reason', '')}")
        elif pending.kind == "stop":
            await self._sync_done("A_STOP")
        elif pending.kind == "stat":
            await self._apply_stat(pending, msg)
            await self._sync_done("B_STAT")

    async def _on_job_result(self, pending: Pending, msg: dict[str, Any]) -> None:
        job = self.inflight
        jid = pending.context.get("jid")
        if job is None or job.jid != jid:
            self.metrics["stale"] += 1
            self._diag("stale_job_result", jid=jid)
            return
        b = self.batch
        error = None
        if msg.get("pid") != job.pid:
            error = f"result pid {msg.get('pid')} does not match job pid {job.pid}"
        else:
            error = check_evidence(msg.get("eval"), job.pid, b.params.N, b.params.K, msg.get("verdict"))
        if error:
            self.metrics["invalid"] += 1
            job.state = "INVALID"
            self._diag("invalid_result", jid=jid, error=error)
            await self._unresolved_or_fault("INVALID_RESULT", error)
            return
        await self._record_verdict(job, msg["verdict"], msg.get("eval"))

    async def _record_verdict(self, job: Job, verdict: str, evidence: Any) -> None:
        b = self.batch
        part = self.parts[job.pid]
        part.status = verdict
        part.verdict = verdict
        job.state = "COMPLETED"
        if verdict == "PASS":
            b.accepted += 1
        else:
            b.rejected += 1
        self.queue.remove(job.pid)
        if self._backpressure:
            self._backpressure = False
            self.bus.publish("backpressure", {"active": False, "capacity": self.queue.capacity})
        self.inflight = None
        self.bus.publish("job.completed", {"jid": job.jid, "pid": job.pid, "verdict": verdict,
                                           "evidence": evidence})
        self._publish_queue()
        await self._after_progress()

    async def _apply_stat(self, pending: Pending, msg: dict[str, Any]) -> None:
        job = self.inflight
        jid = pending.context.get("jid")
        outcome = msg.get("outcome")
        if job is None or job.jid != jid:
            self._diag("stat_for_unknown_job", jid=jid, outcome=outcome)
            return
        if outcome in ("PASS", "FAIL"):
            error = check_evidence(msg.get("eval"), job.pid, self.batch.params.N,
                                   self.batch.params.K, outcome)
            if error is None:
                self._diag("job_recovered", jid=jid, outcome=outcome)
                await self._record_verdict(job, outcome, msg.get("eval"))
            else:
                await self._unresolved_or_fault("INVALID_RESULT", error)
        elif outcome == "IN_PROGRESS":
            job.state = "ACCEPTED"
            completion_ms = self.batch.params.insp_ms + self.cfg.reliability.completion_margin_ms
            self.channels["B"].adopt(self.mids.next(), "job", {}, now=self.clock(),
                                     completion_timeout_s=completion_ms / 1000,
                                     context={"jid": jid, "pid": job.pid})
            self._diag("job_still_running", jid=jid)
        else:  # NONE: the device never executed it, so it is safe to dispatch again
            self._requeue_inflight("device reports no record of job")

    def _requeue_inflight(self, reason: str) -> None:
        job = self.inflight
        if job is None:
            return
        part = self.parts.get(job.pid)
        if part is not None:
            part.status = "QUEUED"
            part.jid = None
        job.state = "REQUEUED"
        self.inflight = None
        self._diag("job_requeued", jid=job.jid, reason=reason)
        self._publish_queue()

    async def _on_refused(self, dev: str, pending: Pending, reason: str) -> None:
        if pending.kind == "job":
            if reason == "BUSY":
                self._requeue_inflight("device busy")
                self.pump_after = self.clock() + self.cfg.reliability.requeue_backoff_ms / 1000
                return
            if reason == "NOT_CONFIGURED":
                self._requeue_inflight("device lost configuration")
                if self.batch is not None:
                    self.batch.b_cfg_session = None
                    await self._begin_resync(run=self.state is SystemState.RUNNING)
                return
            await self._unresolved_or_fault("JOB_REFUSED", reason)
        elif pending.kind == "stat":
            await self._unresolved_or_fault("COMM_FAILURE", f"stat refused: {reason}")
        elif pending.kind in ("cfg", "run", "pause"):
            await self._enter_fault("CMD_REFUSED", f"{pending.kind}: {reason}")
        elif pending.kind == "transport":
            self.pending_transport = None
            self.bus.publish("transport.switch_failed", {
                "transport": pending.context.get("transport"), "reason": reason,
            })
        else:
            self._diag("command_refused", kind=pending.kind, reason=reason)

    # =====================================================================
    # Reliability timers
    # =====================================================================
    async def _tick(self) -> None:
        now = self.clock()
        timeout = self.cfg.timing.hb_timeout_ms / 1000
        for name, status in self.devices.items():
            if status.connected and status.last_hb is not None and now - status.last_hb > timeout:
                self._diag("heartbeat_timeout", device=name)
                await self._on_link_disconnected(name, "HEARTBEAT_TIMEOUT")
                self.links[name].reset()
        for dev in ("A", "B"):
            for outcome in self.channels[dev].poll(now):
                if outcome.kind == "resend":
                    self.metrics["retries"] += 1
                    self._comm("retry", dev, outcome.pending.msg)
                    try:
                        self.links[dev].send_message(outcome.pending.msg)
                    except LinkDown:
                        pass
                elif outcome.kind == "failed":
                    await self._on_failed(dev, outcome.pending, outcome.reason)
        if self.pump_after is not None and now >= self.pump_after:
            self.pump_after = None
            await self._pump()
        if (now - self._last_metrics) * 1000 >= self.cfg.timing.metrics_interval_ms:
            self._publish_metrics(now)

    async def _on_failed(self, dev: str, pending: Pending, reason: str) -> None:
        self.metrics["failed"] += 1
        self._diag("delivery_failure", device=dev, kind=pending.kind, mid=pending.mid, reason=reason)
        if pending.kind == "job":
            job = self.inflight
            if job is not None and job.jid == pending.context.get("jid"):
                if reason == "NO_COMPLETION":
                    job.state = "TIMED_OUT"
                    await self._unresolved_or_fault("INSPECTION_TIMEOUT", f"job {job.jid}")
                else:
                    job.state = "COMM_FAILED"
                    await self._unresolved_or_fault("COMM_FAILURE", f"job {job.jid} {reason}")
        elif pending.kind == "stat":
            await self._unresolved_or_fault("COMM_FAILURE", f"stat {reason}")
        elif pending.kind == "stop":
            if self.batch is not None and self.batch.closing:
                self._diag("stop_unacknowledged", device=dev)
                await self._finalize("STOPPED")
        elif pending.kind == "transport":
            self.pending_transport = None
            self.bus.publish("transport.switch_failed", {
                "transport": pending.context.get("transport"), "reason": reason,
            })
        elif self.batch is not None:
            await self._enter_fault("COMM_FAILURE", f"{pending.kind} {reason}")

    # =====================================================================
    # Sending
    # =====================================================================
    async def _send(self, dev: str, msg_type: str, kind: str, body: dict[str, Any], *,
                    completion_ms: int, context: dict[str, Any] | None = None) -> str:
        if not self.devices[dev].connected:
            raise LinkDown(f"device {dev} not connected")
        rel = self.cfg.reliability
        mid = self.mids.next()
        msg = M.build(msg_type, mid=mid, **body)
        self.channels[dev].track(mid, kind, msg, now=self.clock(),
                                 ack_timeout_s=rel.ack_timeout_ms / 1000,
                                 max_retries=rel.max_retries,
                                 completion_timeout_s=completion_ms / 1000,
                                 context=context or {})
        self.metrics["sent"] += 1
        self.metrics["messages"] += 1
        self._comm("tx", dev, msg)
        self.links[dev].send_message(msg)
        return mid

    async def _try_send_a(self, op: str, kind: str, **extra: Any) -> bool:
        """Best-effort command to ESP32 A. Returns False if A is not connected."""
        if not self.devices["A"].connected:
            return False
        cid = format_id("C", self.counters.allocate("C"))
        try:
            await self._send("A", "cmd", kind, {"cid": cid, "op": op, **extra},
                             completion_ms=self.cfg.reliability.cmd_completion_ms,
                             context={"cid": cid})
        except LinkDown:
            return False
        return True

    async def _send_cfg(self) -> None:
        b = self.batch
        cid = format_id("C", self.counters.allocate("C"))
        p = b.params
        await self._send("B", "cfg", "cfg",
                         {"cid": cid, "N": p.N, "K": p.K, "insp_ms": p.insp_ms},
                         completion_ms=self.cfg.reliability.cmd_completion_ms,
                         context={"cid": cid})

    async def _send_run_a(self) -> None:
        b = self.batch
        cid = format_id("C", self.counters.allocate("C"))
        p = b.params
        await self._send("A", "cmd", "run",
                         {"cid": cid, "op": "RUN", "target": p.target, "cycle_ms": p.cycle_ms,
                          "pid_base": b.pid_base, "next_index": b.produced},
                         completion_ms=self.cfg.reliability.cmd_completion_ms,
                         context={"cid": cid})

    async def _send_stat(self, job: Job) -> None:
        await self._send("B", "stat", "stat", {"jid": job.jid},
                         completion_ms=self.cfg.reliability.cmd_completion_ms,
                         context={"jid": job.jid, "pid": job.pid})

    # =====================================================================
    # Synchronisation (start, resume and reconnect share one path)
    # =====================================================================
    async def _begin_resync(self, *, run: bool) -> None:
        b = self.batch
        if b is None:
            return
        b.resync_active = True
        b.resync_run = run
        b.sync_pending.clear()
        dev_b = self.devices["B"]
        dev_a = self.devices["A"]
        job_pending = self.channels["B"].has_kind("job")
        if b.closing:
            if dev_a.connected and await self._try_send_a("STOP", "stop"):
                b.sync_pending.add("A_STOP")
        else:
            if dev_b.connected and b.b_cfg_session != dev_b.session:
                await self._send_cfg()
                b.sync_pending.add("B_CFG")
            if run and dev_a.connected:
                await self._send_run_a()
                b.sync_pending.add("A_RUN")
        if self.inflight is not None and dev_b.connected and not job_pending:
            await self._send_stat(self.inflight)
            b.sync_pending.add("B_STAT")
        await self._maybe_finish()

    async def _sync_done(self, step: str) -> None:
        if self.batch is None:
            return
        self.batch.sync_pending.discard(step)
        await self._maybe_finish()

    async def _maybe_finish(self) -> None:
        b = self.batch
        if b is None:
            return
        if b.closing:
            if self.inflight is None or not self.devices["B"].connected:
                await self._finalize("STOPPED")
            return
        if not b.resync_active or b.sync_pending:
            return
        if not (self.devices["A"].connected and self.devices["B"].connected):
            return
        b.resync_active = False
        if b.resync_run:
            self.fault = None
            self.pause_reason = None
            self._set_state(SystemState.RUNNING)
            self.bus.publish("sync.complete", {"resumed": True})
            await self._pump()
        else:
            self.bus.publish("sync.complete", {"resumed": False})

    # =====================================================================
    # Faults and batch closing
    # =====================================================================
    async def _unresolved_or_fault(self, code: str, detail: str) -> None:
        if self.batch is not None and self.batch.closing:
            await self._finalize("STOPPED")
        else:
            await self._enter_fault(code, detail)

    async def _enter_fault(self, code: str, detail: str = "") -> None:
        b = self.batch
        if b is None:
            self._diag("fault_without_batch", code=code, detail=detail)
            return
        if b.closing:
            self._diag("fault_while_closing", code=code, detail=detail)
            return
        entry = {"code": code, "detail": detail, "at": wall_clock(), "state_before": self.state.value}
        b.faults.append(entry)
        self.fault = entry
        b.sync_pending.clear()
        b.resync_active = False
        self.pump_after = None
        self._diag("fault", code=code, detail=detail)
        if self.state is not SystemState.FAULT:
            self._set_state(SystemState.FAULT)
            await self._try_send_a("PAUSE", "pause")
        self.bus.publish("fault.raised", entry)

    async def _after_progress(self) -> None:
        b = self.batch
        if b is None:
            return
        if b.closing:
            if self.inflight is None:
                await self._finalize("STOPPED")
            return
        if (b.produced == b.params.target and len(self.queue) == 0
                and self.inflight is None and b.accepted + b.rejected == b.produced):
            await self._finalize("COMPLETE")
            return
        await self._pump()

    async def _finalize(self, status: str) -> None:
        b = self.batch
        if b is None:
            return
        if self.inflight is not None:
            job = self.inflight
            part = self.parts.get(job.pid)
            if part is not None:
                part.status = "UNRESOLVED"
                self.queue.remove(job.pid)
            b.cancelled += 1
            self.inflight = None
            self._diag("job_unresolved_at_close", jid=job.jid, pid=job.pid, state=job.state)
        for part in list(self.queue.items()):
            if part.status == "QUEUED":
                part.status = "CANCELLED"
                b.cancelled += 1
                self.queue.remove(part.pid)
        if status == "COMPLETE":
            await self._try_send_a("STOP", "stop")
        report = self._build_report(b, status)
        self.storage.write_json(f"batches/{b.batch_id}.json", report)
        self.last_report = report
        self.batch = None
        self.parts = {}
        self.pump_after = None
        self.fault = None
        self.pause_reason = None
        self._set_state(SystemState.IDLE)
        self._publish_queue()
        self.bus.publish("batch.completed", report)

    def _build_report(self, b: Batch, status: str) -> dict[str, Any]:
        return {
            "batch_id": b.batch_id,
            "status": status,
            "target": b.params.target,
            "produced": b.produced,
            "accepted": b.accepted,
            "rejected": b.rejected,
            "cancelled": b.cancelled,
            "reconciled": b.accepted + b.rejected + b.cancelled == b.produced,
            "parameters": b.params.as_dict(),
            "pid_range": [format_id("P", b.pid_base), format_id("P", b.pid_base + b.params.target - 1)],
            "faults": b.faults,
            "started_at": b.started_at,
            "finished_at": wall_clock(),
            "parts": [{"pid": p.pid, "status": p.status, "jid": p.jid} for p in self.parts.values()],
            "metrics": dict(self.metrics),
        }

    # =====================================================================
    # Operator API
    # =====================================================================
    async def _api_start(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            bp = BatchParams.from_mapping(params)
        except ValidationError as exc:
            raise ApiError(422, "INVALID_PARAMETERS", str(exc)) from exc
        if self.batch is not None or self.state is not SystemState.IDLE:
            raise ApiError(409, "BATCH_ACTIVE", "a batch is already active")
        if not (self.devices["A"].connected and self.devices["B"].connected):
            raise ApiError(409, "DEVICE_NOT_CONNECTED", "both ESP32 A and ESP32 B must be connected")
        batch_id = format_id("B", self.counters.allocate("B"))
        pid_base = self.counters.allocate("P", bp.target)
        self.batch = Batch(batch_id=batch_id, params=bp, pid_base=pid_base, started_at=wall_clock())
        self.parts = {}
        self.fault = None
        self.pause_reason = None
        self._set_state(SystemState.RUNNING)
        self.bus.publish("batch.started", self._batch_view())
        await self._begin_resync(run=True)
        return {"batch_id": batch_id, "pid_first": format_id("P", pid_base),
                "pid_last": format_id("P", pid_base + bp.target - 1)}

    async def _api_pause(self, _params: dict[str, Any]) -> dict[str, Any]:
        if self.batch is None or self.batch.closing or self.state is not SystemState.RUNNING:
            raise ApiError(409, "INVALID_STATE", f"cannot pause from state {self.state.value}")
        self.pause_reason = "operator"
        self._set_state(SystemState.PAUSED)
        await self._try_send_a("PAUSE", "pause")
        return {"state": self.state.value}

    async def _api_resume(self, _params: dict[str, Any]) -> dict[str, Any]:
        if self.batch is None or self.batch.closing:
            raise ApiError(409, "NO_ACTIVE_BATCH", "no batch to resume")
        if self.state not in (SystemState.PAUSED, SystemState.FAULT):
            raise ApiError(409, "INVALID_STATE", f"cannot resume from state {self.state.value}")
        if not (self.devices["A"].connected and self.devices["B"].connected):
            raise ApiError(409, "DEVICE_NOT_CONNECTED", "both devices must be connected to resume")
        await self._begin_resync(run=True)
        return {"state": self.state.value, "syncing": self.batch is not None and self.batch.resync_active}

    async def _api_stop(self, _params: dict[str, Any]) -> dict[str, Any]:
        if self.batch is None:
            raise ApiError(409, "NO_ACTIVE_BATCH", "no batch to stop")
        if self.batch.closing:
            raise ApiError(409, "ALREADY_STOPPING", "batch is already closing")
        self.batch.closing = True
        self.pump_after = None
        for part in list(self.queue.items()):
            if part.status == "QUEUED":
                part.status = "CANCELLED"
                self.batch.cancelled += 1
                self.queue.remove(part.pid)
        self._publish_queue()
        self.bus.publish("batch.stopping", {"batch_id": self.batch.batch_id,
                                            "awaiting_inspection": self.inflight is not None})
        await self._begin_resync(run=False)
        return {"status": "STOPPING" if self.batch is not None else "STOPPED"}

    async def _api_transport(self, params: dict[str, Any]) -> dict[str, Any]:
        target = params.get("transport")
        if target not in ("tcp", "udp", "mqtt", "modbus"):
            raise ApiError(422, "INVALID_TRANSPORT", "transport must be tcp, udp, mqtt, or modbus")
        if self.batch is not None or self.state is not SystemState.IDLE:
            raise ApiError(409, "BATCH_ACTIVE", "protocol can only change while the line is idle")
        if self.transport_manager is None:
            raise ApiError(503, "TRANSPORT_SWITCH_UNAVAILABLE", "runtime transport switching is unavailable")
        if self.pending_transport is not None:
            raise ApiError(409, "TRANSPORT_SWITCH_PENDING", "a protocol switch is already in progress")
        modbus_host = params.get("modbus_host")
        if target == "modbus" and (
            not isinstance(modbus_host, str) or not modbus_host.strip()
        ):
            raise ApiError(422, "INVALID_MODBUS_HOST", "an ESP32 B Modbus server address is required")
        if target == self.current_transport:
            return {"status": "unchanged", "transport": target}
        if not self.devices["B"].connected:
            raise ApiError(409, "DEVICE_NOT_CONNECTED", "ESP32 B must be connected to request a switch")
        try:
            await self._send("B", "transport", "transport", {"transport": target},
                             completion_ms=10_000,
                             context={"transport": target, "modbus_host": modbus_host})
        except LinkDown as exc:
            raise ApiError(409, "DEVICE_NOT_CONNECTED", str(exc)) from exc
        self.pending_transport = target
        self.bus.publish("transport.switching", {"transport": target})
        return {"status": "switching", "transport": target}

    async def _finish_transport_switch(self, target: str, modbus_host: str | None) -> None:
        try:
            await self.transport_manager.switch(target, modbus_host)
            self.current_transport = target
            self.bus.publish("transport.changed", {"transport": target})
        except (OSError, ConnectionError, RuntimeError, ValueError) as exc:
            self.bus.publish("transport.switch_failed", {
                "transport": target, "reason": str(exc),
            })
        finally:
            self.pending_transport = None

    async def _api_status(self, _params: dict[str, Any]) -> dict[str, Any]:
        return self.snapshot()

    # =====================================================================
    # Views and telemetry
    # =====================================================================
    def snapshot(self) -> dict[str, Any]:
        return {
            "state": self.state.value,
            "pause_reason": self.pause_reason,
            "fault": self.fault,
            "batch": self._batch_view(),
            "queue": self._queue_view(),
            "inflight": None if self.inflight is None else
            {"jid": self.inflight.jid, "pid": self.inflight.pid, "state": self.inflight.state},
            "devices": {n: self._device_view(n) for n in self.devices},
            "metrics": dict(self.metrics),
            "last_report": self.last_report,
            "backpressure": self._backpressure,
            "transport": {"current": self.current_transport, "pending": self.pending_transport},
        }

    def _batch_view(self) -> dict[str, Any] | None:
        b = self.batch
        if b is None:
            return None
        return {"batch_id": b.batch_id, "produced": b.produced, "accepted": b.accepted,
                "rejected": b.rejected, "cancelled": b.cancelled, "closing": b.closing,
                "parameters": b.params.as_dict(), "pid_base": b.pid_base,
                "started_at": b.started_at, "faults": len(b.faults)}

    def _queue_view(self) -> dict[str, Any]:
        return {"capacity": self.queue.capacity, "length": len(self.queue),
                "items": [{"pid": p.pid, "status": p.status} for p in self.queue.items()]}

    def _device_view(self, dev: str) -> dict[str, Any]:
        s = self.devices[dev]
        age = None if s.last_hb is None else round((self.clock() - s.last_hb) * 1000)
        return {"name": dev, "connected": s.connected, "session": s.session,
                "hb_state": s.hb_state, "hb_age_ms": age}

    def _publish_queue(self) -> None:
        self.bus.publish("queue.update", self._queue_view())

    def _publish_pending_stage(self, pending: Pending | None, stage: str) -> None:
        if pending is None:
            return
        if pending.kind == "job":
            pid = pending.context.get("pid")
            if stage == "accepted" and pid in self.parts:
                self.parts[pid].status = "ACCEPTED"
            elif stage == "delivered" and pid in self.parts:
                self.parts[pid].status = "DELIVERED"
            if self.inflight is not None:
                self.inflight.state = "ACCEPTED" if stage == "accepted" else "DELIVERED"
            self.bus.publish(f"job.{stage}", {"jid": pending.context.get("jid"), "pid": pid,
                                              "mid": pending.mid})
            self._publish_queue()

    def _publish_metrics(self, now: float) -> None:
        interval = max(now - self._last_metrics, 1e-6)
        delta = {k: self.metrics[k] - self._metrics_prev.get(k, 0) for k in self.metrics}
        self.bus.publish("comm.metric", {
            "counters": dict(self.metrics),
            "messages_per_s": round(delta["messages"] / interval, 2),
            "note": "application message counts only; not network throughput",
        })
        self._metrics_prev = dict(self.metrics)
        self._last_metrics = now

    def _set_state(self, new: SystemState) -> None:
        if new is self.state:
            return
        check_transition(self.state, new)
        old = self.state
        self.state = new
        self.bus.publish("state.changed", {"from": old.value, "to": new.value,
                                           "pause_reason": self.pause_reason})

    def _comm(self, direction: str, dev: str, msg: dict[str, Any]) -> None:
        self.storage.record("comm", {"dir": direction, "device": dev, "msg": msg})

    def _diag(self, event: str, **data: Any) -> None:
        self.storage.record("diag", {"kind": event, **data})
