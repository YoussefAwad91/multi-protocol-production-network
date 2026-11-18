"""Deterministic inspection rule (documented, reproducible).

Rule form (fixed):   reject when (num + K) mod N == 0,  otherwise accept.
    num = numeric part of the part identifier (P000123 -> 123)
    N   >= 1 and K >= 0 are assigned by the examiner at run time.

ESP32 B computes the verdict. The gateway never computes a verdict for
production. It only checks that the evidence returned by ESP32 B is internally
consistent with the assigned N and K (see check_evidence).
"""

from __future__ import annotations

from typing import Any

from .identifiers import parse_id

RULE_TEXT = "reject when (num + K) mod N == 0"


def numeric_part(pid: str) -> int:
    prefix, number = parse_id(pid)
    if prefix != "P":
        raise ValueError(f"not a part identifier: {pid}")
    return number


def evaluate(number: int, n: int, k: int) -> dict[str, Any]:
    """Reference evaluation, mirrored by the ESP32 B firmware and the simulator."""
    remainder = (number + k) % n
    return {
        "num": number,
        "N": n,
        "K": k,
        "rem": remainder,
        "rule": RULE_TEXT,
        "verdict": "FAIL" if remainder == 0 else "PASS",
    }


def check_evidence(evidence: Any, pid: str, n: int, k: int, verdict: Any) -> str | None:
    """Return None if the evidence is consistent with the assigned rule, else an error text."""
    if not isinstance(evidence, dict):
        return "missing evidence object"
    try:
        number = numeric_part(pid)
    except ValueError as exc:
        return str(exc)
    expected = evaluate(number, n, k)
    for key in ("num", "N", "K", "rem"):
        if evidence.get(key) != expected[key]:
            return f"evidence field {key}={evidence.get(key)!r}, expected {expected[key]!r}"
    if verdict not in ("PASS", "FAIL"):
        return f"invalid verdict {verdict!r}"
    if verdict != expected["verdict"]:
        return f"verdict {verdict} inconsistent with evidence (rem={expected['rem']})"
    return None
