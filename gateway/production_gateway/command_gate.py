"""Admission gate for inbound MQTT operator commands (Milestone 2, Requirement 2).

Every inbound message passes through `CommandGate.admit` BEFORE the orchestrator
sees it. A message that fails any check is never executed; it is recorded via
`SecurityLog.reject` (security.jsonl + comm.jsonl cross-reference).

Checks, in order:
    wrong_topic           topic does not start with the command prefix
    unauthorised_identity operator ID in the payload is not on the allow-list
    malformed_json        payload is not UTF-8 JSON object
    missing_cmd_id        no string cmd_id
    duplicate_cmd_id      cmd_id already seen (replay protection)
    unknown_command       op not in the supported command set
    invalid_parameter     start parameters missing or out of range

Authentication is enforced by the Mosquitto listener's username/password file
and topic ACL. The allow-listed operator ID is a second-line validation check,
not an authentication credential.
"""

from __future__ import annotations

import json
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from .security import SecurityLog

COMMANDS = ("start", "pause", "resume", "stop", "status")
START_LIMITS = {  # same bounds as web/api.py StartRequest
    "target": (1, 10_000), "cycle_ms": (50, 600_000), "insp_ms": (1, 600_000),
    "N": (1, 1_000_000), "K": (0, 999_999),
}
MAX_SEEN_IDS = 10_000


@dataclass(frozen=True)
class Admitted:
    cmd_id: str
    op: str
    params: dict[str, Any]


class CommandGate:
    def __init__(self, *, topic_prefix: str, allowed_clients: frozenset[str],
                 security: SecurityLog) -> None:
        if not topic_prefix.endswith("/"):
            raise ValueError("topic_prefix must end with '/'")
        self.topic_prefix = topic_prefix
        self.allowed_clients = allowed_clients
        self.security = security
        self._seen: OrderedDict[str, None] = OrderedDict()

    def admit(self, *, topic: str, client_id: str | None, source_ip: str | None,
              raw: bytes) -> Admitted | str:
        """Return an Admitted command, or the SEC id of the logged rejection."""
        def reject(reason: str) -> str:
            return self.security.reject(reason=reason, topic=topic, client_id=client_id,
                                        source_ip=source_ip, raw=raw)

        if not topic.startswith(self.topic_prefix):
            return reject("wrong_topic")
        if client_id not in self.allowed_clients:
            return reject("unauthorised_identity")
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return reject("malformed_json")
        if not isinstance(obj, dict):
            return reject("malformed_json")
        cmd_id = obj.get("cmd_id")
        if not isinstance(cmd_id, str) or not cmd_id or len(cmd_id) > 64:
            return reject("missing_cmd_id")
        if cmd_id in self._seen:
            return reject("duplicate_cmd_id")
        op = obj.get("op")
        if op not in COMMANDS:
            return reject("unknown_command")
        params = {}
        if op == "start":
            params = {k: obj.get(k) for k in START_LIMITS}
            if not _start_params_ok(params):
                return reject("invalid_parameter")
        self._remember(cmd_id)
        return Admitted(cmd_id=cmd_id, op=op, params=params)

    def _remember(self, cmd_id: str) -> None:
        self._seen[cmd_id] = None
        while len(self._seen) > MAX_SEEN_IDS:
            self._seen.popitem(last=False)


def _start_params_ok(params: dict[str, Any]) -> bool:
    for key, (lo, hi) in START_LIMITS.items():
        value = params.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
            return False
    return params["K"] < params["N"]
