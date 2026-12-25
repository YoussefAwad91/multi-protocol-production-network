"""Register map for production JSON messages carried over Modbus TCP."""

CMD_SEQ = 0x0000
CMD_LEN = 0x0001
CMD_DATA = 0x0002
RSP_SEQ = 0x0102
RSP_LEN = 0x0103
RSP_DATA = 0x0104
DATA_WORDS = 256
MAX_FRAME_BYTES = DATA_WORDS * 2
WRITE_MAX_WORDS = 123
READ_MAX_WORDS = 125


def seq_to_word(seq: int) -> int:
    if seq < 0:
        raise ValueError("seq must be >= 0")
    return (seq % 0xFFFF) + 1


def bytes_to_words(frame: bytes) -> list[int]:
    if not frame or len(frame) > MAX_FRAME_BYTES:
        raise ValueError(f"frame length must be 1..{MAX_FRAME_BYTES} bytes")
    padded = frame + b"\x00" * (len(frame) % 2)
    return [(padded[i] << 8) | padded[i + 1] for i in range(0, len(padded), 2)]


def words_to_bytes(words: list[int], length: int) -> bytes:
    if not 0 <= length <= MAX_FRAME_BYTES:
        raise ValueError(f"length out of range: {length}")
    raw = bytearray()
    for word in words:
        raw.extend(((word >> 8) & 0xFF, word & 0xFF))
    return bytes(raw[:length])
