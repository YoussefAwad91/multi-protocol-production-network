"""Application-level reliability tracker (one instance per device channel).

Each tracked message moves through three stages. Each stage has its own timer:

    SENT       waiting for DELIVERY evidence ("rcpt" on TCP, link ACK on serial)
               timeout -> retransmit with the same mid (bounded retries), then NO_DELIVERY
    DELIVERED  waiting for ACCEPTANCE ("ack")
               timeout -> retransmit with the same mid (bounded retries), then NO_ACK
    ACCEPTED   waiting for COMPLETION ("res"), the explicit result
               timeout -> NO_COMPLETION (no retransmission; the work may still be running)

A refused acceptance ("ack" with ok=false) is a confirmed application answer.
It is never retried; the caller decides what the refusal means.

This module is pure logic with an injected clock value `now`, so it is fully
unit-testable without sockets or timers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Stage(str, Enum):
    SENT = "SENT"
    DELIVERED = "DELIVERED"
    ACCEPTED = "ACCEPTED"


@dataclass
class Pending:
    mid: str
    device: str
    kind: str
    msg: dict[str, Any]
    context: dict[str, Any]
    stage: Stage
    retries: int
    max_retries: int
    ack_timeout_s: float
    completion_timeout_s: float
    deadline: float


@dataclass(frozen=True)
class Outcome:
    """Result of a reliability step.

    kind: delivered | accepted | refused | completed | resend | failed | unknown | noop
    """

    kind: str
    pending: Pending | None = None
    reason: str = ""


@dataclass
class ReliableChannel:
    device: str
    _pending: dict[str, Pending] = field(default_factory=dict)

    def __len__(self) -> int:
        return len(self._pending)

    def track(self, mid: str, kind: str, msg: dict[str, Any], *, now: float,
              ack_timeout_s: float, max_retries: int, completion_timeout_s: float,
              context: dict[str, Any] | None = None) -> Pending:
        pending = Pending(
            mid=mid, device=self.device, kind=kind, msg=msg, context=context or {},
            stage=Stage.SENT, retries=0, max_retries=max_retries,
            ack_timeout_s=ack_timeout_s, completion_timeout_s=completion_timeout_s,
            deadline=now + ack_timeout_s,
        )
        self._pending[mid] = pending
        return pending

    def adopt(self, mid: str, kind: str, msg: dict[str, Any], *, now: float,
              completion_timeout_s: float, context: dict[str, Any]) -> Pending:
        """Track a request that is already executing on the device (recovery path)."""
        pending = Pending(
            mid=mid, device=self.device, kind=kind, msg=msg, context=context,
            stage=Stage.ACCEPTED, retries=0, max_retries=0,
            ack_timeout_s=0.0, completion_timeout_s=completion_timeout_s,
            deadline=now + completion_timeout_s,
        )
        self._pending[mid] = pending
        return pending

    def has_kind(self, kind: str) -> bool:
        return any(p.kind == kind for p in self._pending.values())

    def on_delivered(self, mid: str, now: float) -> Outcome:
        pending = self._pending.get(mid)
        if pending is None:
            return Outcome("unknown", reason="no pending message")
        if pending.stage is not Stage.SENT:
            return Outcome("noop", pending)
        pending.stage = Stage.DELIVERED
        pending.retries = 0
        pending.deadline = now + pending.ack_timeout_s
        return Outcome("delivered", pending)

    def on_accepted(self, mid: str, ok: bool, reason: str, now: float) -> Outcome:
        pending = self._pending.get(mid)
        if pending is None:
            return Outcome("unknown", reason="no pending message")
        if not ok:
            del self._pending[mid]
            return Outcome("refused", pending, reason)
        if pending.stage is Stage.ACCEPTED:
            return Outcome("noop", pending)
        pending.stage = Stage.ACCEPTED
        pending.retries = 0
        pending.deadline = now + pending.completion_timeout_s
        return Outcome("accepted", pending)

    def on_completed(self, mid: str) -> Outcome:
        pending = self._pending.pop(mid, None)
        if pending is None:
            return Outcome("unknown", reason="no pending message")
        return Outcome("completed", pending)

    def pop_by_context(self, kind: str, key: str, value: Any) -> Outcome:
        for mid, pending in list(self._pending.items()):
            if pending.kind == kind and pending.context.get(key) == value:
                del self._pending[mid]
                return Outcome("completed", pending)
        return Outcome("unknown", reason=f"no pending {kind} with {key}={value!r}")

    def poll(self, now: float) -> list[Outcome]:
        """Advance timers. Returns resend and failed outcomes."""
        results: list[Outcome] = []
        for mid, pending in list(self._pending.items()):
            if now < pending.deadline:
                continue
            if pending.stage is Stage.ACCEPTED:
                del self._pending[mid]
                results.append(Outcome("failed", pending, "NO_COMPLETION"))
            elif pending.retries < pending.max_retries:
                pending.retries += 1
                pending.deadline = now + pending.ack_timeout_s
                results.append(Outcome("resend", pending))
            else:
                del self._pending[mid]
                reason = "NO_DELIVERY" if pending.stage is Stage.SENT else "NO_ACK"
                results.append(Outcome("failed", pending, reason))
        return results

    def drop_all(self) -> list[Pending]:
        """Forget everything (used on disconnect). Returns what was outstanding."""
        dropped = list(self._pending.values())
        self._pending.clear()
        return dropped
