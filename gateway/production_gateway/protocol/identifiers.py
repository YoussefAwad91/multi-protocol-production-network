"""Identifier formats.

Business IDs: prefix + 6 digits, e.g. P000001, J000001, C000001, B000001.
    P = part, J = inspection job, C = command/configuration, B = batch.
Message IDs (mid): "M" + 4-hex session tag + "-" + 6-digit counter.
    The session tag changes on every gateway start, so message IDs from a
    previous run can never be mistaken for new ones by a device that still
    remembers them.
"""

from __future__ import annotations

import re
import secrets

MAX_NUMBER = 999_999
_ID_PATTERN = re.compile(r"^([PJCB])(\d{6})$")
_MID_PATTERN = re.compile(r"^M[0-9A-F]{4}-\d{6}$")


class IdError(ValueError):
    """Raised for malformed identifiers."""


def format_id(prefix: str, number: int) -> str:
    if prefix not in "PJCB" or len(prefix) != 1:
        raise IdError(f"unknown identifier prefix {prefix!r}")
    if not 1 <= number <= MAX_NUMBER:
        raise IdError(f"identifier number {number} outside 1..{MAX_NUMBER}")
    return f"{prefix}{number:06d}"


def parse_id(text: object) -> tuple[str, int]:
    if not isinstance(text, str):
        raise IdError("identifier must be a string")
    match = _ID_PATTERN.match(text)
    if not match:
        raise IdError(f"malformed identifier {text!r}")
    number = int(match.group(2))
    if number < 1:
        raise IdError("identifier number must be >= 1")
    return match.group(1), number


def is_message_id(text: object) -> bool:
    return isinstance(text, str) and bool(_MID_PATTERN.match(text))


class MessageIds:
    """Generates message IDs for one gateway run."""

    def __init__(self, tag: str | None = None) -> None:
        self.tag = (tag or secrets.token_hex(2)).upper()
        if len(self.tag) != 4:
            raise IdError("session tag must be 4 hex characters")
        self._counter = 0

    def next(self) -> str:
        self._counter += 1
        return f"M{self.tag}-{self._counter:06d}"
