"""Security logging for rejected MQTT commands (Milestone 2, Requirement 2).

Unauthorised or malformed commands are never executed. Each rejection is written
to the `security` stream (security.jsonl) with:
    timestamp, reason, MQTT topic, client ID, source IP, cmd_id if parseable,
    SHA-256 of the raw payload, and a redacted, truncated copy of the payload.

Secrets are never stored: passwords, PSK keys and tokens are masked before the
payload preview is written. The rejection also produces a cross-reference line
for comm.jsonl (rejected: true, security_ref -> security entry id).

Limits: the SHA-256 and redaction are for audit only. Operator authentication
is enforced by Mosquitto's username/password file and topic ACL; ESP32 TLS-PSK
authentication uses a separate listener.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import re
import time
from typing import Any, Callable

Record = Callable[[str, dict[str, Any]], None]

MAX_PREVIEW = 256
SECRET_KEYS = re.compile(r"(pass(word|wd)?|psk|key|secret|token|auth)", re.IGNORECASE)
_KV_SECRET = re.compile(r'("?(?:' + SECRET_KEYS.pattern + r')[^"]*"?\s*[:=]\s*)"?[^",}\s]*"?', re.IGNORECASE)

REASONS = {
    "unauthorised_identity", "malformed_json", "missing_cmd_id", "unknown_command",
    "invalid_parameter", "duplicate_cmd_id", "wrong_topic",
}


def redact(text: str) -> str:
    """Mask secret-looking values in a payload preview and truncate it."""
    masked = _KV_SECRET.sub(lambda m: m.group(1) + '"***"', text)
    if len(masked) > MAX_PREVIEW:
        masked = masked[:MAX_PREVIEW] + "...[truncated]"
    return masked


def payload_digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def parse_cmd_id(raw: bytes) -> str | None:
    """Return the cmd_id if the payload is JSON with a string cmd_id, else None."""
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if isinstance(obj, dict) and isinstance(obj.get("cmd_id"), str):
        return obj["cmd_id"][:64]
    return None


class SecurityLog:
    """Writes rejection records to the `security` and `comm` streams."""

    def __init__(self, record: Record, clock: Callable[[], float] = time.time) -> None:
        self._record = record
        self._clock = clock
        self._ids = itertools.count(1)

    def reject(self, *, reason: str, topic: str, client_id: str | None,
               source_ip: str | None, raw: bytes) -> str:
        if reason not in REASONS:
            raise ValueError(f"unknown rejection reason {reason!r}")
        security_id = f"SEC{next(self._ids):06d}"
        cmd_id = parse_cmd_id(raw)
        preview = redact(raw.decode("utf-8", errors="replace"))
        entry = {
            "security_id": security_id,
            "ts": round(self._clock(), 3),
            "reason": reason,
            "topic": topic,
            "client_id": client_id,
            "source_ip": source_ip,
            "cmd_id": cmd_id,
            "payload_sha256": payload_digest(raw),
            "payload_preview": preview,
        }
        self._record("security", entry)
        self._record("comm", {
            "ts": entry["ts"],
            "direction": "rx",
            "transport": "mqtt",
            "topic": topic,
            "cmd_id": cmd_id,
            "rejected": True,
            "security_ref": security_id,
            "reason": reason,
        })
        return security_id
