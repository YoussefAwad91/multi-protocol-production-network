"""Batch, part and job records, plus validation of examiner parameters."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class ValidationError(ValueError):
    pass


def _int_field(params: dict[str, Any], name: str, lo: int, hi: int) -> int:
    value = params.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"'{name}' must be an integer")
    if not lo <= value <= hi:
        raise ValidationError(f"'{name}' must be between {lo} and {hi}, got {value}")
    return value


@dataclass(frozen=True)
class BatchParams:
    """Examiner-assigned parameters. Never defaulted: every field is required."""

    target: int
    cycle_ms: int
    insp_ms: int
    N: int
    K: int

    @classmethod
    def from_mapping(cls, params: dict[str, Any]) -> "BatchParams":
        target = _int_field(params, "target", 1, 10_000)
        cycle_ms = _int_field(params, "cycle_ms", 50, 600_000)
        insp_ms = _int_field(params, "insp_ms", 50, 600_000)
        n = _int_field(params, "N", 1, 1_000_000)
        k = _int_field(params, "K", 0, n - 1)
        return cls(target=target, cycle_ms=cycle_ms, insp_ms=insp_ms, N=n, K=k)

    def as_dict(self) -> dict[str, int]:
        return {"target": self.target, "cycle_ms": self.cycle_ms, "insp_ms": self.insp_ms,
                "N": self.N, "K": self.K}


@dataclass
class Part:
    pid: str
    status: str = "QUEUED"   # QUEUED, DISPATCHED, DELIVERED, ACCEPTED, PASS, FAIL, CANCELLED, UNRESOLVED
    jid: str | None = None
    verdict: str | None = None


@dataclass
class Job:
    jid: str
    pid: str
    state: str = "DISPATCHED"  # DISPATCHED, DELIVERED, ACCEPTED, COMPLETED, TIMED_OUT, COMM_FAILED, UNKNOWN, ...


@dataclass
class Batch:
    batch_id: str
    params: BatchParams
    pid_base: int
    started_at: str
    produced: int = 0
    accepted: int = 0
    rejected: int = 0
    cancelled: int = 0
    closing: bool = False
    faults: list[dict[str, Any]] = field(default_factory=list)
    b_cfg_session: str | None = None
    sync_pending: set[str] = field(default_factory=set)
    resync_active: bool = False
    resync_run: bool = False

    def pid_for_index(self, index: int) -> str:
        from ..protocol.identifiers import format_id
        return format_id("P", self.pid_base + index)

    def pid_in_range(self, number: int) -> bool:
        return self.pid_base <= number < self.pid_base + self.params.target
