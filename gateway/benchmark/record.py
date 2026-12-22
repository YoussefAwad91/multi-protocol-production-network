"""Benchmark Application Test Record (ATR) for Milestone 2.

Layout (big-endian):
    test_id      2 bytes   identifies the benchmark run
    seq          4 bytes   starts at 0
    payload_len  2 bytes   16, 64 or 128
    payload      payload_len bytes, payload[i] = (seq + i) mod 256
    crc16        2 bytes   CRC-16/CCITT-FALSE over header + payload

The CRC detects accidental corruption only. It is not security.
"""

from __future__ import annotations

import struct

from production_gateway.protocol.crc import crc16_ccitt_false

HEADER = struct.Struct(">HIH")
HEADER_LEN = HEADER.size  # 8
CRC = struct.Struct(">H")
ALLOWED_PAYLOAD_LENGTHS = (16, 64, 128)

OK = "ok"
CORRUPT = "corrupt"
WRONG_SEQ = "wrong_seq"
WRONG_LEN = "wrong_len"
WRONG_TEST = "wrong_test_id"
SHORT = "short"


def make_payload(seq: int, length: int) -> bytes:
    return bytes((seq + i) % 256 for i in range(length))


def encode(test_id: int, seq: int, payload_len: int) -> bytes:
    if payload_len not in ALLOWED_PAYLOAD_LENGTHS:
        raise ValueError(f"payload_len must be one of {ALLOWED_PAYLOAD_LENGTHS}, got {payload_len}")
    if not 0 <= test_id <= 0xFFFF or not 0 <= seq <= 0xFFFFFFFF:
        raise ValueError("test_id or seq out of range")
    body = HEADER.pack(test_id, seq, payload_len) + make_payload(seq, payload_len)
    return body + CRC.pack(crc16_ccitt_false(body))


def frame_length(payload_len: int) -> int:
    return HEADER_LEN + payload_len + CRC.size


def decode(data: bytes) -> tuple[int, int, int, bytes]:
    """Parse without validation. Raises ValueError if too short for the header."""
    if len(data) < HEADER_LEN:
        raise ValueError("short header")
    test_id, seq, plen = HEADER.unpack_from(data)
    return test_id, seq, plen, data[HEADER_LEN:HEADER_LEN + plen]


def validate(data: bytes, expect_test_id: int, expect_seq: int, expect_len: int) -> str:
    """Return OK or the first failing check, in this order:
    short, wrong_len, wrong_test_id, wrong_seq, corrupt (payload pattern or CRC)."""
    need = frame_length(expect_len)
    if len(data) < need:
        return SHORT
    if len(data) != need:
        return WRONG_LEN
    test_id, seq, plen = HEADER.unpack_from(data)
    if plen != expect_len:
        return WRONG_LEN
    if test_id != expect_test_id:
        return WRONG_TEST
    if seq != expect_seq:
        return WRONG_SEQ
    body = data[:-CRC.size]
    crc_rx = CRC.unpack_from(data, len(data) - CRC.size)[0]
    if body[HEADER_LEN:] != make_payload(seq, plen):
        return CORRUPT
    if crc16_ccitt_false(body) != crc_rx:
        return CORRUPT
    return OK
