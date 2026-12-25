"""Deduplicate archived benchmark evidence and generate submission statistics.

Run from the gateway directory:
    python -m benchmark.analyze_archive
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import statistics
from collections import Counter, defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "benchmark_results"
CANONICAL_NAME = "20261223T021500Z_submission_complete"
PROTOCOL_ORDER = ["tcp", "udp", "usb_serial", "mqtt_qos0", "mqtt_qos1", "modbus_tcp"]
PROTOCOL_LABELS = {
    "tcp": "TCP",
    "udp": "UDP",
    "usb_serial": "USB serial",
    "mqtt_qos0": "MQTT QoS 0",
    "mqtt_qos1": "MQTT QoS 1",
    "modbus_tcp": "Modbus TCP",
}
PROTOCOL_COLORS = {
    "tcp": "#35D6C3",
    "udp": "#FFC857",
    "usb_serial": "#8EA2FF",
    "mqtt_qos0": "#FF7895",
    "mqtt_qos1": "#C59BFF",
    "modbus_tcp": "#58C4DD",
}
PALETTE = {
    "background": "#10142D",
    "axes": "#1C2345",
    "foreground": "#F4F5FB",
    "grid": "#40496C",
    "teal": "#35D6C3",
    "gold": "#FFC857",
}
FAULTS = ["none", "omit", "duplicate", "corrupt"]
METRICS = [
    "success_rate",
    "rtt_mean_ms",
    "rtt_median_ms",
    "rtt_p95_ms",
    "rtt_std_ms",
    "jitter_ms",
    "goodput_Bps",
    "recovery_s",
]
SUMMARY_SIGNATURE_FIELDS = (
    "protocol",
    "fault",
    "payload_len",
    "rate_req_hz",
    "repetition",
    "sent",
    "valid",
    "success_rate",
    "rtt_median_ms",
    "rtt_p95_ms",
    "goodput_Bps",
    "recovery_s",
)
RAW_NAME = re.compile(
    r"^(?P<protocol>.+)_(?P<fault>none|omit|duplicate|corrupt|disconnect)"
    r"_p(?P<payload>\d+)_r(?P<rate>[\d.]+)_rep(?P<repetition>\d+)\.csv$"
)
T_CRITICAL_95 = {
    1: 12.706,
    2: 4.303,
    3: 3.182,
    4: 2.776,
    5: 2.571,
    6: 2.447,
    7: 2.365,
    8: 2.306,
    9: 2.262,
    10: 2.228,
    11: 2.201,
    12: 2.179,
    13: 2.160,
    14: 2.145,
    15: 2.131,
    16: 2.120,
    17: 2.110,
    18: 2.101,
    19: 2.093,
    20: 2.086,
    21: 2.080,
    22: 2.074,
    23: 2.069,
    24: 2.064,
    25: 2.060,
    26: 2.056,
    27: 2.052,
    28: 2.048,
    29: 2.045,
    30: 2.042,
}


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _number(value):
    if value is None or value == "":
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _condition_name(row: dict) -> str:
    rate = _number(row.get("rate_req_hz"))
    payload = _number(row.get("payload_len"))
    repetition = _number(row.get("repetition"))
    if None in (rate, payload, repetition):
        return ""
    return (
        f"{row.get('protocol')}_{row.get('fault')}_p{int(payload)}"
        f"_r{rate:g}_rep{int(repetition)}.csv"
    )


def _summary_raw_path(summary_path: Path, row: dict[str, str]) -> Path | None:
    referenced = row.get("raw_file", "")
    if referenced:
        path = (summary_path.parent / referenced).resolve()
        if path.is_file():
            return path
    name = _condition_name(row)
    if name:
        candidate = summary_path.parent / "raw" / name
        if candidate.is_file():
            return candidate.resolve()
    return None


def _raw_metadata(path: Path) -> dict:
    match = RAW_NAME.match(path.name)
    if not match:
        raise ValueError(f"cannot infer run condition from raw filename: {path}")
    values = match.groupdict()
    return {
        "protocol": values["protocol"],
        "fault": values["fault"],
        "payload_len": int(values["payload"]),
        "rate_req_hz": float(values["rate"]),
        "repetition": int(values["repetition"]),
        "test_id": "",
        "sent": "",
        "fault_every": "",
    }


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    values = sorted(values)
    if len(values) == 1:
        return values[0]
    rank = (len(values) - 1) * pct / 100.0
    lo = math.floor(rank)
    hi = math.ceil(rank)
    return values[lo] + (values[hi] - values[lo]) * (rank - lo)


def _relative(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _raw_summary(path: Path, metadata: dict, digest: str, archive: str, root: Path) -> dict:
    rows = _read_csv(path)
    statuses = Counter(row.get("status", "") for row in rows)
    successful = [
        (_number(row.get("seq")), _number(row.get("rtt_ms")))
        for row in rows
        if row.get("status") == "ok" and _number(row.get("rtt_ms")) is not None
    ]
    successful.sort(key=lambda item: item[0] if item[0] is not None else -1)
    rtts = [value for _, value in successful]
    sent = len(rows)
    valid = len(rtts)
    result = {
        **metadata,
        "sent": sent,
        "valid": valid,
        "success_rate": valid / sent if sent else None,
        "rtt_mean_ms": statistics.fmean(rtts) if rtts else None,
        "rtt_median_ms": statistics.median(rtts) if rtts else None,
        "rtt_p95_ms": _percentile(rtts, 95),
        "rtt_std_ms": statistics.stdev(rtts) if len(rtts) > 1 else None,
        "jitter_ms": (
            statistics.fmean(abs(b - a) for a, b in zip(rtts, rtts[1:]))
            if len(rtts) > 1
            else None
        ),
        "goodput_Bps": None,
        "recovery_s": None,
        "err_missing": statuses.get("missing", 0),
        "err_corrupt": statuses.get("corrupt", 0),
        "err_duplicate": None,
        "err_late": None,
        "err_out_of_order": None,
        "err_other": None,
        "_raw_sha256": digest,
        "_raw_path": _relative(path, root),
        "_summary_path": "",
        "_archive": archive,
        "_scope": "supplemental_raw_only",
        "_metrics_source": "raw_csv",
        "_raw_statuses": json.dumps(dict(sorted(statuses.items())), sort_keys=True),
    }
    return result


def _summary_record(
    row: dict[str, str],
    summary_path: Path,
    raw_path: Path | None,
    canonical: Path,
    root: Path,
) -> dict:
    numeric = (
        "fault_every",
        "payload_len",
        "rate_req_hz",
        "rate_achieved_hz",
        "repetition",
        "test_id",
        "sent",
        "valid",
        *METRICS,
        "err_missing",
        "err_corrupt",
        "err_duplicate",
        "err_late",
        "err_out_of_order",
        "err_other",
    )
    result = dict(row)
    for key in numeric:
        result[key] = _number(row.get(key))
    is_canonical = summary_path.parent.resolve() == canonical.resolve()
    result.update(
        {
            "_raw_sha256": _sha256(raw_path) if raw_path else "",
            "_raw_path": _relative(raw_path, root) if raw_path else "",
            "_summary_path": _relative(summary_path, root),
            "_archive": summary_path.parent.name,
            "_scope": "canonical" if is_canonical else "supplemental_summary",
            "_metrics_source": "summary_csv",
            "_raw_statuses": "",
        }
    )
    return result


def _signature(row: dict) -> tuple:
    return tuple(row.get(key) for key in SUMMARY_SIGNATURE_FIELDS)


def collect_runs(root: Path, canonical: Path) -> tuple[list[dict], list[dict], dict]:
    raw_paths = sorted(
        path
        for path in root.rglob("*.csv")
        if path.name != "summary.csv" and "raw" in path.parts
    )
    summaries = sorted(root.rglob("summary.csv"), key=lambda path: (
        path.parent.resolve() != canonical.resolve(),
        str(path).casefold(),
    ))
    records_by_hash: dict[str, dict] = {}
    summary_without_raw: list[dict] = []
    conflicts: list[dict] = []
    summary_rows = 0
    linked_summaries = 0

    for summary_path in summaries:
        for row in _read_csv(summary_path):
            summary_rows += 1
            raw_path = _summary_raw_path(summary_path, row)
            record = _summary_record(row, summary_path, raw_path, canonical, root)
            if raw_path is None:
                summary_without_raw.append(record)
                continue
            linked_summaries += 1
            digest = record["_raw_sha256"]
            existing = records_by_hash.get(digest)
            if existing is None:
                records_by_hash[digest] = record
            elif _signature(existing) != _signature(record):
                conflicts.append(
                    {
                        "sha256": digest,
                        "kept_source": existing["_summary_path"],
                        "other_source": record["_summary_path"],
                        "kept_metrics": json.dumps(_signature(existing)),
                        "other_metrics": json.dumps(_signature(record)),
                    }
                )

    raw_hashes: dict[str, list[Path]] = defaultdict(list)
    for path in raw_paths:
        raw_hashes[_sha256(path)].append(path)

    for digest, paths in raw_hashes.items():
        if digest in records_by_hash:
            continue
        path = min(
            paths,
            key=lambda item: (
                item.parents[1].resolve() != canonical.resolve(),
                str(item).casefold(),
            ),
        )
        metadata = _raw_metadata(path)
        records_by_hash[digest] = _raw_summary(
            path, metadata, digest, path.parents[1].name, root
        )

    for record in summary_without_raw:
        signature = _signature(record)
        existing = next(
            (
                candidate
                for candidate in records_by_hash.values()
                if candidate["_raw_sha256"]
                and candidate.get("protocol") == record.get("protocol")
                and candidate.get("fault") == record.get("fault")
                and candidate.get("payload_len") == record.get("payload_len")
                and candidate.get("rate_req_hz") == record.get("rate_req_hz")
                and candidate.get("repetition") == record.get("repetition")
                and candidate.get("test_id") == record.get("test_id")
                and _signature(candidate) == signature
            ),
            None,
        )
        if existing is None:
            key = (
                record.get("protocol"),
                record.get("fault"),
                record.get("payload_len"),
                record.get("rate_req_hz"),
                record.get("repetition"),
                record.get("test_id"),
                signature,
            )
            record["_dedupe_key"] = json.dumps(key, sort_keys=True, default=str)
            if not any(
                item.get("_dedupe_key") == record["_dedupe_key"]
                for item in records_by_hash.values()
            ):
                records_by_hash[f"summary-only-{len(records_by_hash)}"] = record

    inventory = []
    for digest, paths in sorted(raw_hashes.items()):
        representative = min(paths, key=lambda item: str(item).casefold())
        rows = _read_csv(representative)
        statuses = Counter(row.get("status", "") for row in rows)
        inventory.append(
            {
                "sha256": digest,
                "representative_path": _relative(representative, root),
                "archive": representative.parents[1].name,
                "copies": len(paths),
                "duplicate_copies": len(paths) - 1,
                "raw_rows": len(rows),
                "status_counts": json.dumps(dict(sorted(statuses.items())), sort_keys=True),
                "has_summary": digest in records_by_hash
                and records_by_hash[digest].get("_metrics_source") == "summary_csv",
                "scope": (
                    "canonical"
                    if any(path.parents[1].resolve() == canonical.resolve() for path in paths)
                    else "supplemental"
                ),
            }
        )

    records = list(records_by_hash.values())
    counts = {
        "summary_files": len(summaries),
        "source_summary_rows": summary_rows,
        "summary_rows_with_raw": linked_summaries,
        "raw_files": len(raw_paths),
        "unique_raw_hashes": len(raw_hashes),
        "duplicate_raw_copies": len(raw_paths) - len(raw_hashes),
        "raw_only_unique_runs": sum(
            record.get("_metrics_source") == "raw_csv" for record in records
        ),
        "summary_only_unique_runs": sum(not record.get("_raw_sha256") for record in records),
        "unique_run_records": len(records),
        "summary_metric_conflicts": len(conflicts),
    }
    return records, inventory, {**counts, "conflicts": conflicts}


def _mean_ci(values: list[float]) -> tuple[float | None, float | None, float | None, float | None]:
    if not values:
        return None, None, None, None
    mean = statistics.fmean(values)
    if len(values) < 2:
        return mean, None, None, None
    sd = statistics.stdev(values)
    margin = T_CRITICAL_95.get(len(values) - 1, 1.96) * sd / math.sqrt(len(values))
    return mean, sd, mean - margin, mean + margin


def _condition_rows(records: list[dict]) -> list[dict]:
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for record in records:
        for scope in ("canonical", "all_archived"):
            if scope == "canonical" and record.get("_scope") != "canonical":
                continue
            key = (
                scope,
                record.get("protocol", ""),
                record.get("fault", ""),
                record.get("payload_len", ""),
                record.get("rate_req_hz", ""),
            )
            groups[key].append(record)
    output = []
    for (scope, protocol, fault, payload, rate), rows in sorted(groups.items()):
        out = {
            "scope": scope,
            "protocol": protocol,
            "fault": fault,
            "payload_len": payload,
            "rate_req_hz": rate,
            "runs": len(rows),
        }
        for metric in METRICS:
            values = [
                value
                for row in rows
                if (value := _number(row.get(metric))) is not None
            ]
            mean, sd, low, high = _mean_ci(values)
            out[f"{metric}_mean"] = mean
            out[f"{metric}_sd"] = sd
            out[f"{metric}_ci95_low"] = low
            out[f"{metric}_ci95_high"] = high
            out[f"{metric}_n"] = len(values)
        output.append(out)
    return output


def _fault_rows(records: list[dict]) -> list[dict]:
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for record in records:
        if record.get("fault") not in FAULTS:
            continue
        for scope in ("canonical", "all_archived"):
            if scope == "canonical" and record.get("_scope") != "canonical":
                continue
            groups[(scope, record.get("protocol", ""), record.get("fault", ""))].append(record)
    output = []
    for (scope, protocol, fault), rows in sorted(groups.items()):
        successes = [
            value for row in rows if (value := _number(row.get("success_rate"))) is not None
        ]
        mean, sd, low, high = _mean_ci(successes)
        output.append(
            {
                "scope": scope,
                "protocol": protocol,
                "fault": fault,
                "runs": len(rows),
                "success_rate_mean": mean,
                "success_rate_sd": sd,
                "success_rate_ci95_low": low,
                "success_rate_ci95_high": high,
            }
        )
    return output


def _protocol_rows(records: list[dict]) -> list[dict]:
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for record in records:
        if record.get("fault") not in ("none", "disconnect"):
            continue
        rate = _number(record.get("rate_req_hz"))
        for scope in ("canonical", "all_archived"):
            if scope == "canonical" and record.get("_scope") != "canonical":
                continue
            groups[(scope, record.get("protocol", ""), record.get("fault", ""), rate)].append(record)
    output = []
    for (scope, protocol, fault, rate), rows in sorted(groups.items()):
        out = {
            "scope": scope,
            "protocol": protocol,
            "fault": fault,
            "rate_req_hz": rate,
            "runs": len(rows),
        }
        for metric in METRICS:
            values = [
                value
                for row in rows
                if (value := _number(row.get(metric))) is not None
            ]
            mean, sd, low, high = _mean_ci(values)
            out[f"{metric}_mean"] = mean
            out[f"{metric}_sd"] = sd
            out[f"{metric}_ci95_low"] = low
            out[f"{metric}_ci95_high"] = high
            out[f"{metric}_n"] = len(values)
        output.append(out)
    return output


def _write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    keys = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=keys, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _theme() -> None:
    plt.rcParams.update(
        {
            "figure.facecolor": PALETTE["background"],
            "axes.facecolor": PALETTE["axes"],
            "axes.edgecolor": PALETTE["grid"],
            "axes.labelcolor": PALETTE["foreground"],
            "text.color": PALETTE["foreground"],
            "xtick.color": PALETTE["foreground"],
            "ytick.color": PALETTE["foreground"],
            "grid.color": PALETTE["grid"],
            "legend.facecolor": PALETTE["axes"],
            "legend.edgecolor": PALETTE["grid"],
            "savefig.facecolor": PALETTE["background"],
            "font.family": "DejaVu Sans",
        }
    )


def _canonical_clean_50(records: list[dict]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for row in records:
        if (
            row.get("_scope") == "canonical"
            and row.get("fault") == "none"
            and _number(row.get("rate_req_hz")) == 50
        ):
            groups[row["protocol"]].append(row)
    return groups


def _plot_clean_comparison(records: list[dict], out: Path) -> None:
    groups = _canonical_clean_50(records)
    protocols = [name for name in PROTOCOL_ORDER if groups.get(name)]
    fig, axes = plt.subplots(1, 2, figsize=(12, 5.2))
    x = list(range(len(protocols)))
    for axis, metric, title, label in (
        (axes[0], "rtt_median_ms", "Typical latency", "Median RTT (ms)"),
        (axes[1], "rtt_p95_ms", "Tail latency", "P95 RTT (ms)"),
    ):
        means, errors = [], []
        for protocol in protocols:
            values = [
                value
                for row in groups[protocol]
                if (value := _number(row.get(metric))) is not None
            ]
            mean, _sd, low, high = _mean_ci(values)
            means.append(mean)
            errors.append((mean - low, high - mean) if low is not None else (0, 0))
        axis.bar(
            x,
            means,
            yerr=list(zip(*errors)),
            capsize=4,
            color=[PROTOCOL_COLORS[name] for name in protocols],
            edgecolor=PALETTE["foreground"],
            linewidth=0.5,
        )
        axis.set_title(title)
        axis.set_ylabel(label)
        axis.set_xticks(x, [PROTOCOL_LABELS[name] for name in protocols], rotation=28, ha="right")
        axis.grid(axis="y", alpha=0.45)
        axis.set_axisbelow(True)
    fig.suptitle("Fault-free performance at requested 50 Hz", fontsize=15, weight="bold")
    fig.text(
        0.5,
        0.01,
        "Mean of run-level metrics across payloads and repetitions; whiskers are 95% t intervals.",
        ha="center",
        color=PALETTE["foreground"],
        fontsize=9,
    )
    fig.tight_layout(rect=(0, 0.06, 1, 0.92))
    fig.savefig(out, dpi=180)
    plt.close(fig)


def _plot_fault_success(records: list[dict], out: Path) -> None:
    selected = [
        row
        for row in records
        if row.get("_scope") == "canonical" and row.get("fault") in FAULTS
    ]
    protocols = [
        protocol
        for protocol in PROTOCOL_ORDER
        if any(row.get("protocol") == protocol for row in selected)
    ]
    width = 0.18
    fig, axis = plt.subplots(figsize=(10.5, 5.2))
    colors = [PALETTE["teal"], PALETTE["gold"], "#FF7895", "#8EA2FF"]
    for fault_index, fault in enumerate(FAULTS):
        means = []
        for protocol in protocols:
            values = [
                value
                for row in selected
                if row.get("protocol") == protocol
                and row.get("fault") == fault
                and (value := _number(row.get("success_rate"))) is not None
            ]
            means.append(100 * statistics.fmean(values) if values else math.nan)
        positions = [
            index + (fault_index - (len(FAULTS) - 1) / 2) * width
            for index in range(len(protocols))
        ]
        axis.bar(positions, means, width, label=fault.capitalize(), color=colors[fault_index])
    fig.suptitle("Message success under injected conditions", y=0.98)
    axis.set_ylabel("Successful messages (%)")
    axis.set_ylim(0, 105)
    axis.set_xticks(range(len(protocols)), [PROTOCOL_LABELS[name] for name in protocols], rotation=20, ha="right")
    axis.grid(axis="y", alpha=0.45)
    axis.set_axisbelow(True)
    axis.legend(ncols=4, loc="lower center", bbox_to_anchor=(0.5, 1.08), frameon=False)
    fig.tight_layout(rect=(0, 0, 1, 0.82))
    fig.savefig(out, dpi=180)
    plt.close(fig)


def _plot_50hz_goodput_jitter(records: list[dict], out: Path) -> None:
    groups = _canonical_clean_50(records)
    protocols = [name for name in PROTOCOL_ORDER if groups.get(name)]
    fig, axes = plt.subplots(1, 2, figsize=(12, 5.2))
    for axis, metric, title, ylabel, color in (
        (axes[0], "goodput_Bps", "Useful throughput", "Goodput (B/s)", PALETTE["teal"]),
        (axes[1], "jitter_ms", "Inter-message variation", "Jitter (ms)", PALETTE["gold"]),
    ):
        values_by_protocol = []
        for protocol in protocols:
            values_by_protocol.append(
                [
                    value
                    for row in groups[protocol]
                    if (value := _number(row.get(metric))) is not None
                ]
            )
        means, errors = [], []
        for values in values_by_protocol:
            mean, _sd, low, high = _mean_ci(values)
            means.append(mean)
            errors.append((mean - low, high - mean) if low is not None else (0, 0))
        axis.bar(
            range(len(protocols)),
            means,
            yerr=list(zip(*errors)),
            capsize=4,
            color=color,
            edgecolor=PALETTE["foreground"],
            linewidth=0.5,
        )
        axis.set_title(title)
        axis.set_ylabel(ylabel)
        axis.set_xticks(range(len(protocols)), [PROTOCOL_LABELS[name] for name in protocols], rotation=28, ha="right")
        axis.grid(axis="y", alpha=0.45)
        axis.set_axisbelow(True)
    fig.suptitle("Useful throughput and jitter at 50 Hz", fontsize=15, weight="bold")
    fig.text(
        0.5,
        0.01,
        "Fault-free canonical runs; whiskers are 95% t intervals.",
        ha="center",
        color=PALETTE["foreground"],
        fontsize=9,
    )
    fig.tight_layout(rect=(0, 0.06, 1, 0.92))
    fig.savefig(out, dpi=180)
    plt.close(fig)


def _plot_recovery(records: list[dict], out: Path) -> None:
    rows = [
        row
        for row in records
        if row.get("_scope") == "canonical"
        and row.get("fault") == "disconnect"
        and _number(row.get("recovery_s")) is not None
    ]
    rows.sort(key=lambda row: PROTOCOL_ORDER.index(row["protocol"]) if row["protocol"] in PROTOCOL_ORDER else 99)
    fig, axis = plt.subplots(figsize=(8, 4.8))
    protocols = [row["protocol"] for row in rows]
    values = [_number(row["recovery_s"]) for row in rows]
    axis.bar(
        range(len(rows)),
        values,
        color=[PROTOCOL_COLORS.get(protocol, PALETTE["gold"]) for protocol in protocols],
        edgecolor=PALETTE["foreground"],
        linewidth=0.5,
    )
    for index, value in enumerate(values):
        axis.text(index, value, f"{value:.3f}s", ha="center", va="bottom", fontsize=9)
    axis.set_title("PC-side disconnect/reopen recovery")
    axis.set_ylabel("Recovery time (s)")
    axis.set_xticks(range(len(rows)), [PROTOCOL_LABELS.get(p, p) for p in protocols], rotation=20, ha="right")
    axis.grid(axis="y", alpha=0.45)
    axis.set_axisbelow(True)
    fig.text(
        0.5,
        0.01,
        "One recorded test per protocol; not a Wi-Fi or power-loss test.",
        ha="center",
        color=PALETTE["foreground"],
        fontsize=9,
    )
    fig.tight_layout(rect=(0, 0.06, 1, 1))
    fig.savefig(out, dpi=180)
    plt.close(fig)


def _plot_rate_latency(records: list[dict], out: Path) -> None:
    selected = [
        row
        for row in records
        if row.get("_scope") == "canonical"
        and row.get("fault") == "none"
        and _number(row.get("payload_len")) == 64
    ]
    protocols = [
        protocol
        for protocol in PROTOCOL_ORDER
        if any(row.get("protocol") == protocol for row in selected)
    ]
    fig, axis = plt.subplots(figsize=(10.5, 5.2))
    width = 0.18
    rates = [10, 50]
    for rate_index, rate in enumerate(rates):
        means = []
        errors = []
        for protocol in protocols:
            values = [
                value
                for row in selected
                if row.get("protocol") == protocol
                and _number(row.get("rate_req_hz")) == rate
                and (value := _number(row.get("rtt_p95_ms"))) is not None
            ]
            mean, _sd, low, high = _mean_ci(values)
            means.append(mean or 0)
            errors.append((mean - low, high - mean) if low is not None else (0, 0))
        positions = [
            index + (rate_index - (len(rates) - 1) / 2) * width
            for index in range(len(protocols))
        ]
        axis.bar(
            positions,
            means,
            width,
            yerr=list(zip(*errors)),
            capsize=3,
            label=f"{rate} Hz",
            color=[PALETTE["teal"], PALETTE["gold"]][rate_index],
            alpha=0.95,
        )
    axis.set_title("P95 RTT by requested message rate (64-byte payload)")
    axis.set_ylabel("P95 RTT (ms)")
    axis.set_xticks(range(len(protocols)), [PROTOCOL_LABELS[name] for name in protocols], rotation=20, ha="right")
    axis.grid(axis="y", alpha=0.45)
    axis.set_axisbelow(True)
    axis.legend(
        frameon=False,
        ncols=2,
        loc="lower center",
        bbox_to_anchor=(0.5, 1.01),
    )
    fig.tight_layout()
    fig.savefig(out, dpi=180)
    plt.close(fig)


def _plot_payload_latency(records: list[dict], out: Path) -> None:
    selected = [
        row
        for row in records
        if row.get("_scope") == "canonical"
        and row.get("fault") == "none"
        and _number(row.get("rate_req_hz")) == 50
    ]
    payloads = [16, 64, 128]
    protocols = [
        protocol
        for protocol in PROTOCOL_ORDER
        if any(row.get("protocol") == protocol for row in selected)
    ]
    fig, axes = plt.subplots(1, 2, figsize=(13, 5.2))
    for axis, metric, title in (
        (axes[0], "rtt_median_ms", "Median RTT"),
        (axes[1], "rtt_p95_ms", "P95 RTT"),
    ):
        for protocol in protocols:
            means, lower, upper = [], [], []
            for payload in payloads:
                values = [
                    value
                    for row in selected
                    if row.get("protocol") == protocol
                    and _number(row.get("payload_len")) == payload
                    and (value := _number(row.get(metric))) is not None
                ]
                mean, _sd, low, high = _mean_ci(values)
                means.append(mean)
                lower.append(mean - low if low is not None else 0)
                upper.append(high - mean if high is not None else 0)
            axis.errorbar(
                payloads,
                means,
                yerr=[lower, upper],
                marker="o",
                capsize=3,
                linewidth=1.8,
                color=PROTOCOL_COLORS[protocol],
                label=PROTOCOL_LABELS[protocol],
            )
        axis.set_title(title)
        axis.set_xlabel("Application payload (bytes)")
        axis.set_ylabel("Round-trip time (ms)")
        axis.set_xticks(payloads)
        axis.grid(axis="y", alpha=0.45)
        axis.set_axisbelow(True)
    axes[1].legend(frameon=False, fontsize=8)
    fig.suptitle("Payload-size sensitivity at requested 50 Hz", fontsize=15, weight="bold")
    fig.text(
        0.5,
        0.01,
        "Canonical fault-free runs; points are run-level means by payload, whiskers are 95% t intervals.",
        ha="center",
        color=PALETTE["foreground"],
        fontsize=9,
    )
    fig.tight_layout(rect=(0, 0.06, 1, 0.92))
    fig.savefig(out, dpi=180)
    plt.close(fig)


def _plot_payload_goodput(records: list[dict], out: Path) -> None:
    selected = [
        row
        for row in records
        if row.get("_scope") == "canonical" and row.get("fault") == "none"
    ]
    payloads = [16, 64, 128]
    protocols = [
        protocol
        for protocol in PROTOCOL_ORDER
        if any(row.get("protocol") == protocol for row in selected)
    ]
    fig, axes = plt.subplots(1, 2, figsize=(13, 5.2))
    for axis, rate in zip(axes, (10, 50)):
        for protocol in protocols:
            means, lower, upper = [], [], []
            for payload in payloads:
                values = [
                    value
                    for row in selected
                    if row.get("protocol") == protocol
                    and _number(row.get("payload_len")) == payload
                    and _number(row.get("rate_req_hz")) == rate
                    and (value := _number(row.get("goodput_Bps"))) is not None
                ]
                mean, _sd, low, high = _mean_ci(values)
                means.append(mean)
                lower.append(mean - low if low is not None else 0)
                upper.append(high - mean if high is not None else 0)
            axis.errorbar(
                payloads,
                means,
                yerr=[lower, upper],
                marker="o",
                capsize=3,
                linewidth=1.8,
                color=PROTOCOL_COLORS[protocol],
                label=PROTOCOL_LABELS[protocol],
            )
        axis.set_title(f"Requested {rate} Hz")
        axis.set_xlabel("Application payload (bytes)")
        axis.set_ylabel("Useful goodput (B/s)")
        axis.set_xticks(payloads)
        axis.grid(axis="y", alpha=0.45)
        axis.set_axisbelow(True)
    axes[1].legend(frameon=False, fontsize=8)
    fig.suptitle("Useful goodput versus payload size", fontsize=15, weight="bold")
    fig.text(
        0.5,
        0.01,
        "Canonical fault-free runs; whiskers are 95% t intervals. Goodput counts valid application payload only.",
        ha="center",
        color=PALETTE["foreground"],
        fontsize=9,
    )
    fig.tight_layout(rect=(0, 0.06, 1, 0.92))
    fig.savefig(out, dpi=180)
    plt.close(fig)


def _plot_latency_goodput_tradeoff(records: list[dict], out: Path) -> None:
    groups = _canonical_clean_50(records)
    fig, axis = plt.subplots(figsize=(8.5, 5.6))
    for protocol in PROTOCOL_ORDER:
        rows = groups.get(protocol, [])
        medians = [
            value
            for row in rows
            if (value := _number(row.get("rtt_median_ms"))) is not None
        ]
        goodputs = [
            value
            for row in rows
            if (value := _number(row.get("goodput_Bps"))) is not None
        ]
        if not medians or not goodputs:
            continue
        x = statistics.fmean(medians)
        y = statistics.fmean(goodputs)
        axis.scatter(
            x,
            y,
            s=95,
            color=PROTOCOL_COLORS[protocol],
            edgecolor=PALETTE["foreground"],
            linewidth=0.7,
            zorder=3,
        )
        axis.annotate(
            PROTOCOL_LABELS[protocol],
            (x, y),
            xytext=(7, 6),
            textcoords="offset points",
            fontsize=9,
        )
    axis.set_title("Latency–goodput trade-off at requested 50 Hz")
    axis.set_xlabel("Mean run-level median RTT (ms; lower is better)")
    axis.set_ylabel("Mean useful goodput (B/s; higher is better)")
    axis.grid(alpha=0.45)
    axis.set_axisbelow(True)
    fig.text(
        0.5,
        0.01,
        "Each point averages the nine canonical fault-free runs across payload sizes and repetitions.",
        ha="center",
        color=PALETTE["foreground"],
        fontsize=9,
    )
    fig.tight_layout(rect=(0, 0.06, 1, 0.9))
    fig.savefig(out, dpi=180)
    plt.close(fig)


def _plot_rate_tracking(records: list[dict], out: Path) -> None:
    selected = [
        row
        for row in records
        if row.get("_scope") == "canonical"
        and row.get("fault") == "none"
        and _number(row.get("payload_len")) == 64
    ]
    protocols = [
        protocol
        for protocol in PROTOCOL_ORDER
        if any(row.get("protocol") == protocol for row in selected)
    ]
    rates = [10, 50]
    width = 0.34
    fig, axis = plt.subplots(figsize=(10.5, 5.2))
    for rate_index, rate in enumerate(rates):
        means, lower, upper = [], [], []
        for protocol in protocols:
            values = [
                100 * achieved / rate
                for row in selected
                if row.get("protocol") == protocol
                and _number(row.get("rate_req_hz")) == rate
                and (achieved := _number(row.get("rate_achieved_hz"))) is not None
            ]
            mean, _sd, low, high = _mean_ci(values)
            means.append(mean or 0)
            lower.append(min(mean - low, mean) if low is not None else 0)
            upper.append(high - mean if high is not None else 0)
        positions = [
            index + (rate_index - (len(rates) - 1) / 2) * width
            for index in range(len(protocols))
        ]
        axis.bar(
            positions,
            means,
            width,
            yerr=[lower, upper],
            capsize=3,
            label=f"{rate} Hz requested",
            color=[PALETTE["teal"], PALETTE["gold"]][rate_index],
            edgecolor=PALETTE["foreground"],
            linewidth=0.5,
        )
    axis.axhline(100, color=PALETTE["foreground"], linestyle="--", linewidth=1, alpha=0.8)
    axis.set_title("Achieved send rate relative to requested rate")
    axis.set_ylabel("Achieved / requested (%)")
    axis.set_ylim(bottom=0)
    axis.set_xticks(range(len(protocols)), [PROTOCOL_LABELS[name] for name in protocols], rotation=25, ha="right")
    axis.grid(axis="y", alpha=0.45)
    axis.set_axisbelow(True)
    axis.legend(frameon=False)
    fig.text(
        0.5,
        0.01,
        "Canonical fault-free 64-byte runs; error bars are 95% t intervals. 100% marks exact rate tracking.",
        ha="center",
        color=PALETTE["foreground"],
        fontsize=9,
    )
    fig.tight_layout(rect=(0, 0.06, 1, 1))
    fig.savefig(out, dpi=180)
    plt.close(fig)


def _plot_tail_inflation(records: list[dict], out: Path) -> None:
    selected = [
        row
        for row in records
        if row.get("_scope") == "canonical"
        and row.get("fault") == "none"
        and _number(row.get("payload_len")) == 64
    ]
    protocols = [
        protocol
        for protocol in PROTOCOL_ORDER
        if any(row.get("protocol") == protocol for row in selected)
    ]
    rates = [10, 50]
    width = 0.34
    fig, axis = plt.subplots(figsize=(10.5, 5.2))
    for rate_index, rate in enumerate(rates):
        means, lower, upper = [], [], []
        for protocol in protocols:
            values = [
                p95 / median
                for row in selected
                if row.get("protocol") == protocol
                and _number(row.get("rate_req_hz")) == rate
                and (median := _number(row.get("rtt_median_ms"))) not in (None, 0)
                and (p95 := _number(row.get("rtt_p95_ms"))) is not None
            ]
            mean, _sd, low, high = _mean_ci(values)
            means.append(mean or 0)
            lower.append(min(mean - low, mean) if low is not None else 0)
            upper.append(high - mean if high is not None else 0)
        positions = [
            index + (rate_index - (len(rates) - 1) / 2) * width
            for index in range(len(protocols))
        ]
        axis.bar(
            positions,
            means,
            width,
            yerr=[lower, upper],
            capsize=3,
            label=f"{rate} Hz",
            color=[PALETTE["teal"], PALETTE["gold"]][rate_index],
            edgecolor=PALETTE["foreground"],
            linewidth=0.5,
        )
    axis.set_title("Tail-latency inflation over typical latency")
    axis.set_ylabel("Mean run-level P95 RTT / median RTT")
    axis.set_xticks(range(len(protocols)), [PROTOCOL_LABELS[name] for name in protocols], rotation=25, ha="right")
    axis.grid(axis="y", alpha=0.45)
    axis.set_axisbelow(True)
    axis.legend(
        frameon=False,
        ncols=2,
        loc="upper right",
    )
    fig.text(
        0.5,
        0.01,
        "64-byte fault-free runs; a lower ratio means the high-latency tail is closer to typical RTT.",
        ha="center",
        color=PALETTE["foreground"],
        fontsize=9,
    )
    fig.tight_layout(rect=(0, 0.06, 1, 1))
    fig.savefig(out, dpi=180)
    plt.close(fig)


def _plot_outcome_matrix(records: list[dict], out: Path) -> None:
    protocols = [
        protocol
        for protocol in PROTOCOL_ORDER
        if any(
            row.get("_scope") == "canonical"
            and row.get("protocol") == protocol
            and row.get("fault") in FAULTS
            for row in records
        )
    ]
    matrix = []
    for protocol in protocols:
        row_values = []
        for fault in FAULTS:
            values = [
                100 * value
                for row in records
                if row.get("_scope") == "canonical"
                and row.get("protocol") == protocol
                and row.get("fault") == fault
                and (value := _number(row.get("success_rate"))) is not None
            ]
            row_values.append(statistics.fmean(values) if values else math.nan)
        matrix.append(row_values)

    fig, axis = plt.subplots(figsize=(8.5, 5.8))
    image = axis.imshow(matrix, aspect="auto", cmap="viridis", vmin=94, vmax=100)
    axis.set_xticks(range(len(FAULTS)), [fault.capitalize() for fault in FAULTS])
    axis.set_yticks(
        range(len(protocols)),
        [PROTOCOL_LABELS[protocol] for protocol in protocols],
    )
    axis.set_xlabel("Injected benchmark condition")
    axis.set_ylabel("Protocol")
    axis.set_title("Confusion-matrix-style benchmark outcome matrix")
    for row_index, row_values in enumerate(matrix):
        for column_index, value in enumerate(row_values):
            if math.isnan(value):
                label = "N/A"
            else:
                label = f"{value:.2f}%"
            axis.text(
                column_index,
                row_index,
                label,
                ha="center",
                va="center",
                color=PALETTE["foreground"] if value >= 96 else PALETTE["background"],
                fontsize=9,
                weight="bold",
            )
    colorbar = fig.colorbar(image, ax=axis, fraction=0.035, pad=0.04)
    colorbar.set_label("Mean successful messages (%)")
    axis.grid(False)
    fig.text(
        0.5,
        0.01,
        "Rows are protocols and columns are actual injected conditions; values are row-condition success rates.",
        ha="center",
        color=PALETTE["foreground"],
        fontsize=9,
    )
    fig.tight_layout(rect=(0, 0.06, 1, 1))
    fig.savefig(out, dpi=180)
    plt.close(fig)


def _write_outputs(records: list[dict], inventory: list[dict], counts: dict, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    _write_csv(out / "deduplicated_runs.csv", records)
    _write_csv(out / "raw_inventory.csv", inventory)
    _write_csv(out / "condition_summary.csv", _condition_rows(records))
    _write_csv(out / "fault_summary.csv", _fault_rows(records))
    _write_csv(out / "protocol_summary.csv", _protocol_rows(records))
    _write_csv(out / "summary_conflicts.csv", counts.pop("conflicts"))
    status_by_protocol: dict[str, Counter] = defaultdict(Counter)
    for item in inventory:
        protocol = RAW_NAME.match(Path(item["representative_path"]).name).group("protocol")
        for status, amount in json.loads(item["status_counts"]).items():
            status_by_protocol[protocol][status] += amount
    counts["raw_message_status_counts_by_protocol"] = {
        protocol: dict(sorted(values.items()))
        for protocol, values in sorted(status_by_protocol.items())
    }
    (out / "analysis_inventory.json").write_text(
        json.dumps(counts, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    plots = out / "plots"
    plots.mkdir(exist_ok=True)
    _theme()
    _plot_clean_comparison(records, plots / "clean_50hz_latency.png")
    _plot_fault_success(records, plots / "fault_success.png")
    _plot_50hz_goodput_jitter(records, plots / "clean_50hz_goodput_jitter.png")
    _plot_recovery(records, plots / "disconnect_recovery.png")
    _plot_rate_latency(records, plots / "p95_by_rate_p64.png")
    _plot_payload_latency(records, plots / "latency_by_payload_50hz.png")
    _plot_payload_goodput(records, plots / "goodput_by_payload_and_rate.png")
    _plot_latency_goodput_tradeoff(records, plots / "latency_goodput_tradeoff_50hz.png")
    _plot_rate_tracking(records, plots / "achieved_rate_tracking.png")
    _plot_tail_inflation(records, plots / "tail_latency_inflation.png")
    _plot_outcome_matrix(records, plots / "confusion_style_outcome_matrix.png")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=RESULTS)
    parser.add_argument("--canonical", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=RESULTS / "archive_analysis")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    canonical = (args.canonical or root / CANONICAL_NAME).resolve()
    if not root.is_dir():
        parser.error(f"benchmark archive directory does not exist: {root}")
    if not canonical.is_dir():
        parser.error(f"canonical benchmark directory does not exist: {canonical}")
    records, inventory, counts = collect_runs(root, canonical)
    _write_outputs(records, inventory, counts, args.out.resolve())
    print(
        "Analyzed "
        f"{counts['source_summary_rows']} summary rows and {counts['raw_files']} raw CSVs; "
        f"deduplicated to {counts['unique_run_records']} runs "
        f"({counts['unique_raw_hashes']} unique raw files, "
        f"{counts['duplicate_raw_copies']} duplicate copies)."
    )
    print(f"Statistics and plots written to {args.out.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
