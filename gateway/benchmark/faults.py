"""Controlled fault injection on the PC side (Requirement 4).

Faults are applied to the outgoing request:
    omit        request is not sent                        -> missing
    duplicate   request is sent twice                      -> duplicate
    corrupt     one payload byte flipped AFTER the CRC      -> corrupted
Deterministic: every N-th message, so runs are reproducible.
Disconnect/reconnect is handled by the runner (run_disconnect_test).
"""

from __future__ import annotations

from dataclasses import dataclass

from .record import HEADER_LEN

FAULT_NAMES = ("none", "omit", "duplicate", "corrupt")


@dataclass(frozen=True)
class FaultPlan:
    name: str = "none"
    every: int = 0  # 0 disables; otherwise applies when seq % every == every - 1

    def __post_init__(self):
        if self.name not in FAULT_NAMES:
            raise ValueError(f"unknown fault {self.name!r}")
        if self.name != "none" and self.every <= 0:
            raise ValueError("fault plan needs every >= 1")

    def applies(self, seq: int) -> bool:
        return self.name != "none" and seq % self.every == self.every - 1

    def transform(self, frame: bytes, seq: int) -> list[bytes]:
        """Frames actually transmitted for this message."""
        if not self.applies(seq):
            return [frame]
        if self.name == "omit":
            return []
        if self.name == "duplicate":
            return [frame, frame]
        if self.name == "corrupt":
            flipped = bytearray(frame)
            flipped[HEADER_LEN] ^= 0xFF  # first payload byte; CRC unchanged
            return [bytes(flipped)]
        return [frame]
