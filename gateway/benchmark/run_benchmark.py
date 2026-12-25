"""Run the full benchmark matrix and write raw CSVs, summary, manifest and log.

Examples:
    python -m benchmark.run_benchmark --loopback --messages 50 --reps 1   # PC-only smoke test
    python -m benchmark.run_benchmark --config ../config/benchmark.json   # full run on the lab setup

Outputs in benchmark_results/<UTC timestamp>/:
    raw/<protocol>_<fault>_p<size>_r<rate>_rep<k>.csv   one row per message
    summary.csv                                          one row per run (all metrics)
    manifest.json                                        settings, host, versions, protocols run
    run.log                                              timestamped log of every run
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import logging
import platform
import sys
import time
from pathlib import Path

from . import echo_server, mqtt_modbus, responders, transports
from .faults import FaultPlan
from .runner import run_condition, run_disconnect_test

log = logging.getLogger("benchmark")
ROOT = Path(__file__).resolve().parents[2]
SUMMARY_COLUMNS = [
    "protocol", "fault", "fault_every", "payload_len", "rate_req_hz", "rate_achieved_hz",
    "repetition", "test_id", "sent", "valid", "success_rate", "rtt_mean_ms", "rtt_median_ms",
    "rtt_p95_ms", "rtt_std_ms", "jitter_ms", "goodput_Bps", "err_missing", "err_corrupt",
    "err_duplicate", "err_late", "err_out_of_order", "err_other", "recovery_s",
    "raw_file",
]
RAW_COLUMNS = ["protocol", "repetition", "seq", "t_send_s", "rtt_ms", "status"]
SUPPORTED = {"tcp", "udp", "usb_serial", "mqtt_qos0", "mqtt_qos1", "modbus_tcp"}
NETWORK_PROTOCOLS = ("tcp", "udp", "mqtt_qos0", "mqtt_qos1", "modbus_tcp")


def build_adapter(name: str, cfg: dict):
    p = cfg["protocols"][name]
    if name == "tcp":
        return transports.TcpAdapter(p["host"], p["port"])
    if name == "udp":
        return transports.UdpAdapter(p["host"], p["port"])
    if name == "usb_serial":
        return transports.SlipSerialAdapter(p["port"], p["baud"])
    if name in ("mqtt_qos0", "mqtt_qos1"):
        return mqtt_modbus.MqttAdapter(p["host"], p["port"], p["req_topic"], p["rsp_topic"], p["qos"])
    if name == "modbus_tcp":
        return mqtt_modbus.ModbusTcpAdapter(p["host"], p["port"], p.get("unit_id", 1))
    raise NotImplementedError(f"{name} is not implemented in this build")


def make_plan(cfg: dict, protocols: list[str], messages: int, reps: int, sizes, rates):
    """Yield (protocol, fault_name, payload, rate, rep) for every run."""
    for proto in protocols:
        faults = []
        if cfg.get("include_baseline", True):
            faults.append("none")
        if proto in cfg["fault_protocols"]:
            faults.extend(cfg["fault_types"])
        for fault in faults:
            for size in sizes:
                for rate in rates:
                    for rep in range(1, reps + 1):
                        yield proto, fault, size, rate, rep


def _open_adapter(adapter, protocol: str, max_attempts: int = 3) -> None:
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    for attempt in range(1, max_attempts + 1):
        try:
            adapter.open()
            return
        except OSError as exc:
            if attempt == max_attempts:
                raise
            delay_s = 0.5 * attempt
            log.warning("%s open attempt %d/%d failed: %s; retrying in %.1f s",
                        protocol, attempt, max_attempts, exc, delay_s)
            time.sleep(delay_s)


def run_all(cfg: dict, out_dir: Path, *, protocols: list[str], messages: int, reps: int,
            sizes, rates, loopback: bool) -> list[dict]:
    raw_dir = out_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    summaries: list[dict] = []
    test_counter = 0
    servers = []
    mqtt_echo = None
    if loopback:
        for proto in ("tcp", "udp"):
            srv, port = echo_server.start(proto, "127.0.0.1", 0)
            servers.append(srv)
            cfg["protocols"][proto] = {"host": "127.0.0.1", "port": port}
        if any(p in protocols for p in ("mqtt_qos0", "mqtt_qos1")):
            # Needs a Mosquitto broker on the configured host:port (not started by this code).
            q = cfg["protocols"]["mqtt_qos1"] if "mqtt_qos1" in protocols else cfg["protocols"]["mqtt_qos0"]
            mqtt_echo = responders.start_mqtt_echo(q["host"], q["port"], q["req_topic"], q["rsp_topic"], q["qos"])
        if "modbus_tcp" in protocols:
            m = cfg["protocols"]["modbus_tcp"]
            responders.start_modbus_echo(m["host"], m["port"])
    try:
        for proto, fault_name, size, rate, rep in make_plan(cfg, protocols, messages, reps, sizes, rates):
            test_counter = (test_counter % 0xFFFE) + 1
            plan = FaultPlan(fault_name, cfg["fault_every"] if fault_name != "none" else 0)
            adapter = build_adapter(proto, cfg)
            log.info("run proto=%s fault=%s size=%d rate=%s rep=%d test_id=%d",
                     proto, fault_name, size, rate, rep, test_counter)
            try:
                _open_adapter(adapter, proto)
                res = run_condition(adapter, test_id=test_counter, payload_len=size, messages=messages,
                                    rate_hz=rate, deadline_ms=cfg["deadline_ms"], fault=plan,
                                    protocol=proto, repetition=rep)
            finally:
                adapter.close()
            name = f"{proto}_{fault_name}_p{size}_r{rate}_rep{rep}.csv"
            _write_csv(raw_dir / name, RAW_COLUMNS, res.rows)
            res.summary["raw_file"] = f"raw/{name}"
            summaries.append(res.summary)
            log.info("  valid=%d/%d rtt_median=%s", res.summary["valid"], messages,
                     res.summary["rtt_median_ms"])
        dc = cfg.get("disconnect_test", {})
        if dc.get("enabled"):
            for proto in [p for p in dc["protocols"] if p in protocols]:
                test_counter = (test_counter % 0xFFFE) + 1
                adapter = build_adapter(proto, cfg)
                at = min(dc["at_message"], messages - 1)
                if at != dc["at_message"]:
                    log.warning("disconnect at_message=%d clamped to %d (messages=%d)",
                                dc["at_message"], at, messages)
                log.info("run proto=%s fault=disconnect test_id=%d", proto, test_counter)
                try:
                    res = run_disconnect_test(adapter, test_id=test_counter, payload_len=16,
                                              messages=messages, at_message=at,
                                              deadline_ms=cfg["deadline_ms"], max_wait_s=dc["max_recovery_wait_s"],
                                              protocol=proto, repetition=1)
                finally:
                    adapter.close()
                name = f"{proto}_disconnect_p16_r0_rep1.csv"
                _write_csv(raw_dir / name, RAW_COLUMNS, res.rows)
                res.summary["raw_file"] = f"raw/{name}"
                summaries.append(res.summary)
                log.info("  recovery_s=%s", res.summary.get("recovery_s"))
    finally:
        for srv in servers:
            srv.shutdown()
            srv.server_close()
        if mqtt_echo is not None:
            mqtt_echo.loop_stop()
            mqtt_echo.disconnect()
    return summaries


def _library_versions() -> dict:
    from importlib import metadata
    out = {}
    for pkg in ("paho-mqtt", "pymodbus", "pyserial"):
        try:
            out[pkg] = metadata.version(pkg)
        except metadata.PackageNotFoundError:
            out[pkg] = None
    return out


def _write_csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(ROOT / "config" / "benchmark.json"))
    ap.add_argument("--out", default=None, help="output folder (default benchmark_results/<timestamp>)")
    ap.add_argument("--protocols", nargs="+", default=None,
                    help="subset of: tcp udp usb_serial mqtt_qos0 mqtt_qos1 modbus_tcp")
    ap.add_argument("--messages", type=int, default=None)
    ap.add_argument("--reps", type=int, default=None)
    ap.add_argument("--loopback", action="store_true", help="start PC echo responders (tcp, udp, modbus; mqtt needs a broker)")
    args = ap.parse_args(argv)

    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    messages = args.messages or cfg["messages_per_run"]
    reps = args.reps or cfg["repetitions"]
    protocols = args.protocols or ["tcp", "udp", "usb_serial"]
    unsupported = [p for p in protocols if p not in SUPPORTED]
    if unsupported:
        print(f"not implemented in this build: {unsupported}", file=sys.stderr)
        return 2
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = Path(args.out) if args.out else ROOT / "benchmark_results" / stamp
    out_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s",
                        handlers=[logging.FileHandler(out_dir / "run.log", encoding="utf-8"),
                                  logging.StreamHandler()])
    summaries = run_all(cfg, out_dir, protocols=protocols, messages=messages, reps=reps,
                        sizes=cfg["payload_sizes"], rates=cfg["rates_hz"], loopback=args.loopback)
    with (out_dir / "summary.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=SUMMARY_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for s in summaries:
            writer.writerow({**s, **{k: s.get(k) for k in SUMMARY_COLUMNS}})
    manifest = {
        "finished_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "host": platform.node(), "os": platform.platform(), "python": sys.version.split()[0],
        "messages_per_run": messages, "repetitions": reps, "protocols": protocols,
        "loopback": args.loopback, "runs": len(summaries), "config": cfg,
        "library_versions": _library_versions(),
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    log.info("done: %d runs written to %s", len(summaries), out_dir)
    for handler in logging.getLogger().handlers:
        handler.flush()
        if isinstance(handler, logging.FileHandler):
            handler.close()
            logging.getLogger().removeHandler(handler)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
