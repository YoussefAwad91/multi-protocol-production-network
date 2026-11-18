"""CRC-16/CCITT-FALSE: poly 0x1021, init 0xFFFF, no input/output reflection, xorout 0x0000.

Check value: crc16_ccitt_false(b"123456789") == 0x29B1.
Detects accidental corruption only. It is NOT an authentication mechanism.
"""

POLY = 0x1021
INIT = 0xFFFF
CHECK_INPUT = b"123456789"
CHECK_VALUE = 0x29B1


def crc16_ccitt_false(data: bytes, crc: int = INIT) -> int:
    """Return the CRC-16/CCITT-FALSE of ``data``."""
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ POLY) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc
