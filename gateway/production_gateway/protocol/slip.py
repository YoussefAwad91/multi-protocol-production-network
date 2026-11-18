"""SLIP framing as specified in RFC 1055.

SLIP provides framing only. It gives no reliability and no integrity check;
those are provided by the ATR CRC and the link-level acknowledgement.
"""

END = 0xC0
ESC = 0xDB
ESC_END = 0xDC
ESC_ESC = 0xDD


def encode(frame: bytes) -> bytes:
    """Wrap ``frame`` in SLIP END delimiters, escaping END and ESC bytes."""
    out = bytearray([END])
    for byte in frame:
        if byte == END:
            out += bytes((ESC, ESC_END))
        elif byte == ESC:
            out += bytes((ESC, ESC_ESC))
        else:
            out.append(byte)
    out.append(END)
    return bytes(out)


class SlipDecoder:
    """Incremental SLIP decoder.

    Feed arbitrary byte chunks; complete frames are returned as they close.
    Malformed frames (invalid escape sequence, or longer than ``max_frame``)
    are discarded up to the next END and counted in ``malformed``.
    Empty frames (back-to-back END bytes) are flush characters and are ignored.
    """

    def __init__(self, max_frame: int = 512) -> None:
        self.max_frame = max_frame
        self.malformed = 0
        self._buf = bytearray()
        self._escape = False
        self._discard = False

    def feed(self, data: bytes) -> list[bytes]:
        frames: list[bytes] = []
        for byte in data:
            if byte == END:
                if self._discard or self._escape:
                    self.malformed += 1
                elif self._buf:
                    frames.append(bytes(self._buf))
                self._buf.clear()
                self._escape = False
                self._discard = False
                continue
            if self._discard:
                continue
            if self._escape:
                self._escape = False
                if byte == ESC_END:
                    byte = END
                elif byte == ESC_ESC:
                    byte = ESC
                else:
                    self._discard = True
                    continue
            elif byte == ESC:
                self._escape = True
                continue
            if len(self._buf) >= self.max_frame:
                self._discard = True
                continue
            self._buf.append(byte)
        return frames
