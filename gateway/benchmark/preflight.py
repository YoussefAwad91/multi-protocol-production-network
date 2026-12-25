"""Check that benchmark hardware targets are configured before a real run."""

from __future__ import annotations

import argparse
import json
import socket
import sys
from pathlib import Path


def tcp_open(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(Path(__file__).resolve().parents[2] / "config" / "benchmark.json"))
    args = parser.parse_args()
    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))

    ok = True
    protocols = cfg["protocols"]
    for name in ("tcp", "udp", "mqtt_qos0", "mqtt_qos1", "modbus_tcp"):
        entry = protocols[name]
        host = entry["host"]
        if host in ("127.0.0.1", "localhost", "::1"):
            if name not in ("mqtt_qos0", "mqtt_qos1"):
                print(f"FAIL {name}: loopback address {host} is not a hardware target")
                ok = False

    for name, port in (("tcp", protocols["tcp"]["port"]),
                       ("udp", protocols["udp"]["port"]),
                       ("modbus_tcp", protocols["modbus_tcp"]["port"]),
                       ("mqtt_qos0", protocols["mqtt_qos0"]["port"]),
                       ("mqtt_qos1", protocols["mqtt_qos1"]["port"])):
        entry = protocols[name]
        if name == "udp":
            continue
        available = tcp_open(entry["host"], port)
        print(f"{'PASS' if available else 'FAIL'} {name}: {entry['host']}:{port}")
        ok = ok and available

    usb = protocols["usb_serial"]
    print(f"INFO usb_serial: port={usb['port']} baud={usb['baud']}")
    if usb["port"].strip().upper() in ("COM4", ""):
        print("WARN usb_serial: confirm this COM port belongs to ESP32 A")

    print("PASS preflight" if ok else "FAIL preflight")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
