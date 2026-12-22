"""Comparison plots from a benchmark run (Milestone 2, submission item 7).

Usage:  python -m benchmark.plots ../benchmark_results/<run>
Writes PNG files to <run>/plots/. Values are the mean over repetitions.
STATUS: written WITHOUT being run (matplotlib not installable in the sandbox).
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

PROTOCOL_ORDER = ["tcp", "udp", "usb_serial", "mqtt_qos0", "mqtt_qos1", "modbus_tcp"]
FAULTS = ["none", "omit", "duplicate", "corrupt"]
UNITS = {
    "rtt_median_ms": "RTT median (ms)", "rtt_p95_ms": "RTT p95 (ms)",
    "goodput_Bps": "Goodput (bytes/s)", "jitter_ms": "Jitter (ms)",
}


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def load_summary(run_dir: Path) -> list[dict]:
    with (run_dir / "summary.csv").open(encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _protocols(rows):
    present = {r["protocol"] for r in rows}
    return [p for p in PROTOCOL_ORDER if p in present]


def _mean_by_payload(rows, proto, rate, metric):
    buckets: dict[int, list[float]] = {}
    for r in rows:
        if r["protocol"] == proto and r["fault"] == "none" and _f(r["rate_req_hz"]) == rate:
            v = _f(r[metric])
            if v is not None:
                buckets.setdefault(int(r["payload_len"]), []).append(v)
    xs = sorted(buckets)
    return xs, [sum(buckets[x]) / len(buckets[x]) for x in xs]


def line_plot(rows, metric: str, rate: float, out: Path) -> None:
    fig, ax = plt.subplots(figsize=(7, 4.5))
    for proto in _protocols(rows):
        xs, ys = _mean_by_payload(rows, proto, rate, metric)
        if xs:
            ax.plot(xs, ys, marker="o", label=proto)
    ax.set_xlabel("Payload length (bytes)")
    ax.set_ylabel(UNITS[metric])
    ax.set_title(f"{UNITS[metric]} vs payload, requested {rate:g} Hz, fault-free (mean of reps)")
    ax.set_xticks([16, 64, 128])
    ax.grid(True, alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(out, dpi=150)
    plt.close(fig)


def fault_bar_plot(rows, out: Path) -> None:
    protos = _protocols(rows)
    width = 0.2
    fig, ax = plt.subplots(figsize=(8, 4.5))
    for i, fault in enumerate(FAULTS):
        vals = []
        for proto in protos:
            vs = [_f(r["success_rate"]) for r in rows if r["protocol"] == proto and r["fault"] == fault]
            vs = [v for v in vs if v is not None]
            vals.append(100.0 * sum(vs) / len(vs) if vs else 0.0)
        xs = [j + (i - 1.5) * width for j in range(len(protos))]
        ax.bar(xs, vals, width=width, label=fault)
    ax.set_xticks(range(len(protos)))
    ax.set_xticklabels(protos)
    ax.set_ylabel("Delivery success (%)")
    ax.set_ylim(0, 105)
    ax.set_title("Delivery success by fault type (mean of reps)")
    ax.legend(title="fault")
    fig.tight_layout()
    fig.savefig(out, dpi=150)
    plt.close(fig)


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    run_dir = Path(args[0])
    rows = load_summary(run_dir)
    out_dir = run_dir / "plots"
    out_dir.mkdir(exist_ok=True)
    rates = sorted({_f(r["rate_req_hz"]) for r in rows if r["fault"] == "none" and _f(r["rate_req_hz"])})
    for rate in rates:
        for metric in ("rtt_median_ms", "rtt_p95_ms", "goodput_Bps", "jitter_ms"):
            line_plot(rows, metric, rate, out_dir / f"{metric}_r{rate:g}.png")
    fault_bar_plot(rows, out_dir / "success_by_fault.png")
    print(f"wrote {len(list(out_dir.glob('*.png')))} plots to {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
