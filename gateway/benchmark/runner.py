"""Measurement loop for one benchmark condition.

Each message is sent, then the PC waits for the matching response until the
deadline. Every received frame is classified (see module constants below), so
no error is silently dropped. RTT is measured on the PC with time.perf_counter
(monotonic) from just before the send to the moment the valid response has been
read. Only valid responses contribute to RTT statistics.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from . import record
from .faults import FaultPlan
from .stats import summarize

ERROR_KINDS = ("missing", "corrupt", "duplicate", "late", "out_of_order", "other")
log = logging.getLogger("benchmark.runner")


@dataclass
class RunResult:
    rows: list[dict] = field(default_factory=list)
    summary: dict = field(default_factory=dict)


def _classify_foreign(frame: bytes, test_id: int, cur_seq: int, answered: set[int],
                      errors: dict[str, int]) -> None:
    """Tally a frame that does not complete the current message."""
    try:
        tid, seq, plen, _ = record.decode(frame)
    except ValueError:
        errors["other"] += 1
        return
    if tid != test_id or record.validate(frame, test_id, seq, plen) == record.CORRUPT:
        errors["corrupt"] += 1
    elif seq in answered:
        errors["duplicate"] += 1
    elif seq < cur_seq:
        errors["late"] += 1
        answered.add(seq)
    elif seq > cur_seq:
        errors["out_of_order"] += 1
    else:
        errors["other"] += 1


def run_condition(adapter, *, test_id: int, payload_len: int, messages: int, rate_hz: float,
                  deadline_ms: float, fault: FaultPlan | None = None, drain_s: float = 0.2,
                  protocol: str = "", repetition: int = 0) -> RunResult:
    fault = fault or FaultPlan("none")
    deadline_s = deadline_ms / 1000.0
    errors = {k: 0 for k in ERROR_KINDS}
    answered: set[int] = set()
    rows: list[dict] = []
    rtts: list[float] = []
    valid = 0
    interval = 1.0 / rate_hz if rate_hz > 0 else 0.0

    t0 = time.perf_counter()
    for seq in range(messages):
        if interval:
            target = t0 + seq * interval
            now = time.perf_counter()
            if target > now:
                time.sleep(target - now)
        frame = record.encode(test_id, seq, payload_len)
        t_send = time.perf_counter()
        status = record.SHORT  # overwritten below
        rtt_ms = None
        deadline = t_send + deadline_s
        try:
            for tx in fault.transform(frame, seq):
                adapter.send(tx)
            while True:
                remaining = deadline - time.perf_counter()
                resp = adapter.recv(max(remaining, 0.0)) if remaining > 0 else None
                if resp is None:
                    status = "missing"
                    errors["missing"] += 1
                    break
                t_recv = time.perf_counter()
                tid, rseq, rlen, _ = record.decode(resp) if len(resp) >= record.HEADER_LEN else (None, None, None, None)
                if rseq == seq and tid == test_id:
                    status = record.validate(resp, test_id, seq, payload_len)
                    if status == record.OK:
                        rtt_ms = (t_recv - t_send) * 1000.0
                        valid += 1
                        answered.add(seq)
                        rtts.append(rtt_ms)
                    else:
                        errors["corrupt"] += 1
                        answered.add(seq)
                    break
                _classify_foreign(resp, test_id, seq, answered, errors)
        except OSError as exc:
            status = "missing"
            errors["missing"] += 1
            log.warning("%s transport error at seq=%d; marking missing and reopening adapter: %s",
                        protocol, seq, exc)
            adapter.reset()
        rows.append({
            "protocol": protocol, "repetition": repetition, "seq": seq,
            "t_send_s": round(t_send - t0, 6), "rtt_ms": None if rtt_ms is None else round(rtt_ms, 4),
            "status": "ok" if rtt_ms is not None else status,
        })
    duration = time.perf_counter() - t0

    # Drain frames still in flight (e.g. duplicates) and classify them.
    drain_end = time.perf_counter() + drain_s
    while True:
        remaining = drain_end - time.perf_counter()
        if remaining <= 0:
            break
        resp = adapter.recv(remaining)
        if resp is None:
            break
        _classify_foreign(resp, test_id, messages, answered, errors)

    summary = summarize(rtts, sent=messages, valid=valid,
                        unique_payload_bytes=valid * payload_len,
                        duration_s=duration, errors=errors)
    summary.update({
        "protocol": protocol, "repetition": repetition, "payload_len": payload_len,
        "rate_req_hz": rate_hz, "rate_achieved_hz": round(messages / duration, 4) if duration > 0 else None,
        "fault": fault.name, "fault_every": fault.every, "test_id": test_id,
    })
    return RunResult(rows=rows, summary=summary)


def run_disconnect_test(adapter, *, test_id: int, payload_len: int, messages: int,
                        at_message: int, deadline_ms: float, max_wait_s: float,
                        protocol: str = "", repetition: int = 0) -> RunResult:
    """Reset the PC-side connection before message `at_message`, reconnect, continue.

    Recovery time = from the fault instant (the reset, or the first failed or
    missing response) to the first valid response after reconnection.
    Only the PC side is reset here. A device-side drop (power, Wi-Fi) is a
    manual test and is documented separately.
    """
    deadline_s = deadline_ms / 1000.0
    errors = {k: 0 for k in ERROR_KINDS}
    answered: set[int] = set()
    rows: list[dict] = []
    rtts: list[float] = []
    valid = 0
    recovery_s = None
    injected = False
    opened = False
    t0 = time.perf_counter()
    for seq in range(messages):
        frame = record.encode(test_id, seq, payload_len)
        t_fault = None
        done = False
        while not done:
            try:
                if not opened:
                    adapter.open()
                    opened = True
                if seq == at_message and not injected:
                    injected = True
                    t_fault = time.perf_counter()
                    adapter.reset()
                t_send = time.perf_counter()
                adapter.send(frame)
                resp = adapter.recv(deadline_s)
            except OSError:
                if t_fault is None:
                    t_fault = time.perf_counter()
                if time.perf_counter() - t_fault > max_wait_s:
                    raise TimeoutError(f"no recovery within {max_wait_s} s")
                errors["missing"] += 1
                adapter.close()
                opened = False
                time.sleep(0.2)
                continue
            if resp is None:
                if t_fault is None:
                    t_fault = t_send
                errors["missing"] += 1
                if time.perf_counter() - t_fault > max_wait_s:
                    raise TimeoutError(f"no recovery within {max_wait_s} s")
                continue
            t_recv = time.perf_counter()
            if record.validate(resp, test_id, seq, payload_len) == record.OK:
                rtt = (t_recv - t_send) * 1000.0
                valid += 1
                rtts.append(rtt)
                if t_fault is not None and recovery_s is None:
                    recovery_s = t_recv - t_fault
                rows.append({"protocol": protocol, "repetition": repetition, "seq": seq,
                             "t_send_s": round(t_send - t0, 6), "rtt_ms": round(rtt, 4), "status": "ok"})
            else:
                errors["corrupt"] += 1
                rows.append({"protocol": protocol, "repetition": repetition, "seq": seq,
                             "t_send_s": round(t_send - t0, 6), "rtt_ms": None, "status": "corrupt"})
            answered.add(seq)
            done = True
    duration = time.perf_counter() - t0
    summary = summarize(rtts, sent=messages, valid=valid, unique_payload_bytes=valid * payload_len,
                        duration_s=duration, errors=errors)
    summary.update({"protocol": protocol, "repetition": repetition, "payload_len": payload_len,
                    "rate_req_hz": 0, "rate_achieved_hz": round(messages / duration, 4),
                    "fault": "disconnect", "fault_every": 0, "test_id": test_id,
                    "recovery_s": None if recovery_s is None else round(recovery_s, 4)})
    return RunResult(rows=rows, summary=summary)
