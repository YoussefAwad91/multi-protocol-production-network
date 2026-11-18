"""JSON application envelope shared by the TCP and serial links.

Every message is a JSON object:
    v    schema version (must be 1)
    t    message type, e.g. "hb", "job", "rcpt", "ack", "res"
    mid  message id (one transmission attempt family; retries reuse it)
    ...  type-specific fields (cid / jid / pid / ref / ses / body fields)
"""

from __future__ import annotations

import json
from typing import Any

PROTOCOL_VERSION = 1
MAX_JSON_BYTES = 4096


class MessageError(ValueError):
    """Raised when bytes cannot be decoded into a valid envelope."""


def build(msg_type: str, **fields: Any) -> dict[str, Any]:
    return {"v": PROTOCOL_VERSION, "t": msg_type, **fields}


def encode_json(msg: dict[str, Any]) -> bytes:
    data = json.dumps(msg, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    if len(data) > MAX_JSON_BYTES:
        raise MessageError(f"message of {len(data)} bytes exceeds {MAX_JSON_BYTES}")
    return data


def decode_json(raw: bytes) -> dict[str, Any]:
    if not raw:
        raise MessageError("zero-length message")
    if len(raw) > MAX_JSON_BYTES:
        raise MessageError(f"message of {len(raw)} bytes exceeds {MAX_JSON_BYTES}")
    try:
        msg = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MessageError(f"malformed JSON: {exc}") from exc
    if not isinstance(msg, dict):
        raise MessageError("message root must be a JSON object")
    if msg.get("v") != PROTOCOL_VERSION:
        raise MessageError(f"unsupported schema version {msg.get('v')!r}")
    if not isinstance(msg.get("t"), str):
        raise MessageError("missing message type 't'")
    return msg
