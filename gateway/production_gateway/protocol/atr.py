"""Application Test Record (ATR) encoding.

Layout (multi-byte integers big-endian):
    test_id     2 bytes  identifies the channel / benchmark run
    seq         4 bytes  sequence number (per link, per direction)
    payload_len 2 bytes  number of payload bytes
    payload     N bytes
    crc16       2 bytes  CRC-16/CCITT-FALSE over header + payload

Reserved test_id values used by this project:
    0x0000  control channel (JSON envelopes, production traffic)
    0xFFFF  link-level acknowledgement (empty payload, seq = acknowledged seq)
Benchmark runs in Milestone 2 use any other test_id.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

from .crc import crc16_ccitt_false

HEADER = struct.Struct(">HIH")
HEADER_LEN = HEADER.size  # 8 bytes
CRC_LEN = 2
TEST_ID_CONTROL = 0x0000
TEST_ID_LINK_ACK = 0xFFFF
MAX_PAYLOAD = 256  # control payloads are small JSON envelopes; benchmarks use 16/64/128


class AtrError(ValueError):
    """Raised for malformed or corrupted ATR frames."""


@dataclass(frozen=True)
class Atr:
    test_id: int
    seq: int
    payload: bytes


def encode(test_id: int, seq: int, payload: bytes = b"") -> bytes:
    if len(payload) > MAX_PAYLOAD:
        raise AtrError(f"payload {len(payload)} exceeds MAX_PAYLOAD {MAX_PAYLOAD}")
    if not 0 <= test_id <= 0xFFFF:
        raise AtrError("test_id out of range")
    if not 0 <= seq <= 0xFFFFFFFF:
        raise AtrError("seq out of range")
    body = HEADER.pack(test_id, seq, len(payload)) + payload
    return body + struct.pack(">H", crc16_ccitt_false(body))


def decode(frame: bytes) -> Atr:
    if len(frame) < HEADER_LEN + CRC_LEN:
        raise AtrError("frame shorter than ATR header and CRC")
    test_id, seq, payload_len = HEADER.unpack_from(frame, 0)
    if len(frame) != HEADER_LEN + payload_len + CRC_LEN:
        raise AtrError(f"payload_len {payload_len} does not match frame length {len(frame)}")
    body = frame[:-CRC_LEN]
    (crc_received,) = struct.unpack(">H", frame[-CRC_LEN:])
    if crc16_ccitt_false(body) != crc_received:
        raise AtrError("CRC mismatch")
    return Atr(test_id=test_id, seq=seq, payload=bytes(frame[HEADER_LEN:-CRC_LEN]))


def benchmark_payload(seq: int, length: int) -> bytes:
    """Reproducible benchmark payload: payload[i] = (seq + i) mod 256."""
    return bytes((seq + i) % 256 for i in range(length))
