"""Length-prefix framing for the TCP link: [uint32 big-endian length][UTF-8 JSON].

TCP is a byte stream: one recv() may contain part of a frame or several frames.
The decoder buffers partial data and returns every complete frame.

Rules:
  * declared length > max_frame        -> FrameError (caller closes the connection)
  * declared length == 0               -> returned as b"" (caller rejects it as invalid,
                                          the connection stays open)
  * incomplete frame                   -> buffered until the rest arrives
"""

from __future__ import annotations

import struct

_LEN = struct.Struct(">I")


class FrameError(ValueError):
    """The byte stream is no longer parseable; the connection must be closed."""


class LengthPrefixDecoder:
    def __init__(self, max_frame: int = 4096) -> None:
        self.max_frame = max_frame
        self._buf = bytearray()

    @property
    def buffered(self) -> int:
        return len(self._buf)

    def feed(self, data: bytes) -> list[bytes]:
        self._buf += data
        frames: list[bytes] = []
        while len(self._buf) >= _LEN.size:
            (length,) = _LEN.unpack_from(self._buf, 0)
            if length > self.max_frame:
                raise FrameError(f"declared length {length} exceeds max {self.max_frame}")
            if len(self._buf) < _LEN.size + length:
                break
            frames.append(bytes(self._buf[_LEN.size:_LEN.size + length]))
            del self._buf[:_LEN.size + length]
        return frames


def encode(payload: bytes, max_frame: int = 4096) -> bytes:
    if len(payload) > max_frame:
        raise FrameError(f"payload {len(payload)} exceeds max {max_frame}")
    return _LEN.pack(len(payload)) + payload
