"""Statistics for benchmark runs.

Definitions (times in milliseconds unless stated):
    RTT mean / median        arithmetic mean and median of successful RTTs
    p95                      linear-interpolated 95th percentile (numpy 'linear' method)
    RTT std                  sample standard deviation (n-1)
    jitter                   mean absolute difference between consecutive successful RTTs
    goodput_Bps              unique, validated payload bytes per second of the run
                             (headers, CRC, retries and duplicates excluded)
    success_rate             valid response within the deadline / messages sent
"""

from __future__ import annotations

import math
import statistics


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return math.nan
    data = sorted(values)
    if len(data) == 1:
        return data[0]
    rank = (len(data) - 1) * pct / 100.0
    lo = math.floor(rank)
    hi = math.ceil(rank)
    return data[lo] + (data[hi] - data[lo]) * (rank - lo)


def jitter(values: list[float]) -> float:
    if len(values) < 2:
        return math.nan
    diffs = [abs(b - a) for a, b in zip(values, values[1:])]
    return sum(diffs) / len(diffs)


def _clean(x: float | None) -> float | None:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return None
    return round(x, 4)


def summarize(rtts_ms: list[float], *, sent: int, valid: int, unique_payload_bytes: int,
              duration_s: float, errors: dict[str, int]) -> dict:
    return {
        "sent": sent,
        "valid": valid,
        "success_rate": round(valid / sent, 6) if sent else None,
        "rtt_mean_ms": _clean(statistics.fmean(rtts_ms)) if rtts_ms else None,
        "rtt_median_ms": _clean(float(statistics.median(rtts_ms))) if rtts_ms else None,
        "rtt_p95_ms": _clean(percentile(rtts_ms, 95)),
        "rtt_std_ms": _clean(statistics.stdev(rtts_ms)) if len(rtts_ms) > 1 else None,
        "jitter_ms": _clean(jitter(rtts_ms)),
        "goodput_Bps": round(unique_payload_bytes / duration_s, 3) if duration_s > 0 else None,
        **{f"err_{k}": v for k, v in errors.items()},
    }
