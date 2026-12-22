"""Modbus TCP register map for the inspection link (Milestone 2, team-designed).

Pure Python (no third-party imports) so it can be unit-tested anywhere.
Holding registers, unit ID 1, 16-bit big-endian words. Full description:
04_Message_Specification.md in the project root.

Handshake (gateway = Modbus client, ESP32 B = Modbus server):
  1. Gateway writes CMD_LEN + CMD_DATA (one FC16 write, 70 words). Write success
     is DELIVERY ONLY, not completion.
  2. Gateway writes CMD_SEQ (one FC06 write). This commits the request.
  3. Device copies the request, writes RSP_LEN + RSP_DATA, and writes RSP_SEQ
     last. RSP_SEQ == the committed word is the completion event.
  4. Gateway polls the response block until RSP_SEQ equals its pending word.
     Any other RSP_SEQ is stale and ignored.

CMD_SEQ / RSP_SEQ carry seq_to_word(seq), which is never 0 (0 = idle).
"""

from __future__ import annotations

UNIT_ID = 1

CMD_SEQ = 0x0000          # gateway writes; commits the request
CMD_LEN = 0x0001          # frame length in bytes
CMD_DATA = 0x0002         # 69 words = 138 bytes (largest ATR frame, 128-byte payload)
RSP_SEQ = 0x0050          # device writes LAST; completion marker
RSP_LEN = 0x0051          # echoed frame length in bytes
RSP_DATA = 0x0052         # 69 words of the response frame

DATA_WORDS = 69
MAX_FRAME_BYTES = DATA_WORDS * 2  # 138
CMD_BLOCK_COUNT = 1 + DATA_WORDS  # CMD_LEN..CMD_DATA end = 70 words
RSP_BLOCK_START = RSP_SEQ
RSP_BLOCK_COUNT = 2 + DATA_WORDS  # RSP_SEQ, RSP_LEN, data = 71 words


def seq_to_word(seq: int) -> int:
    """Map an ATR sequence number to a non-zero 16-bit handshake word (1..65535)."""
    if seq < 0:
        raise ValueError("seq must be >= 0")
    return (seq % 0xFFFF) + 1


def frame_to_words(frame: bytes) -> list[int]:
    """Pack frame bytes into DATA_WORDS big-endian words, zero-padded to 138 bytes."""
    if len(frame) > MAX_FRAME_BYTES:
        raise ValueError(f"frame too long for register block: {len(frame)} > {MAX_FRAME_BYTES}")
    padded = frame + b"\x00" * (MAX_FRAME_BYTES - len(frame))
    return [(padded[i] << 8) | padded[i + 1] for i in range(0, MAX_FRAME_BYTES, 2)]


def words_to_bytes(words: list[int], length: int) -> bytes:
    """Unpack words to bytes and cut to the length given in the LEN register."""
    if not 0 <= length <= MAX_FRAME_BYTES:
        raise ValueError(f"length out of range: {length}")
    raw = bytearray()
    for w in words:
        raw.append((w >> 8) & 0xFF)
        raw.append(w & 0xFF)
    return bytes(raw[:length])


def command_block(frame: bytes) -> list[int]:
    """The 70 words written by step 1: [CMD_LEN, data...]."""
    return [len(frame)] + frame_to_words(frame)


def device_respond(cmd_seq: int, cmd_block: list[int]) -> list[int] | None:
    """Device-side logic (used by the PC loopback responder and as the spec for ESP32 B).

    Returns the RSP block (RSP_SEQ, RSP_LEN, data...) to write, or None if idle.
    The device echoes exactly what it received; it does not validate the payload
    (validation stays on the PC, as in the TCP/UDP harness).
    """
    if cmd_seq == 0:
        return None
    if len(cmd_block) != CMD_BLOCK_COUNT:
        raise ValueError("cmd_block must have CMD_BLOCK_COUNT words")
    length = cmd_block[0]
    if not 0 < length <= MAX_FRAME_BYTES:
        length = 0
    return [cmd_seq, length] + list(cmd_block[1:])
