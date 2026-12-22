"""Gateway entry point: wires storage, links, orchestrator and HTTP/WebSocket together.

Run:  python -m production_gateway --config ../config/gateway.json
Relative paths in the configuration are resolved against the project root,
which is the parent directory of the config/ folder.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from .core.config import ConfigError, GatewayConfig, load_config
from .core.counters import IdAllocator
from .core.events import EventBus
from .links.serial_link import PySerialStream, SerialLink, TcpByteStream
from .links.tcp_link import TcpInspectionLink
from .orchestrator import Orchestrator
from .storage import Storage
from .mqtt_operator import MqttOperatorBridge


def _resolve(root: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (root / path)


def build_system(cfg: GatewayConfig, root: Path):
    """Create every component. Returns (orchestrator, storage, links, bus, lifecycle)."""
    storage_dir = _resolve(root, cfg.storage.dir)
    storage = Storage(storage_dir)
    counters = IdAllocator(storage_dir / "state" / "counters.json")
    bus = EventBus(storage)
    links: dict[str, object] = {}
    orch = Orchestrator(cfg, counters, links, bus, storage)

    tcp_b = TcpInspectionLink("B", cfg.network.bind_ip, cfg.network.tcp_port,
                              cfg.tcp.max_frame_bytes, orch.post, storage.record)
    if cfg.serial.mode == "pyserial":
        def factory():
            return PySerialStream(cfg.serial.port, cfg.serial.baud)
    else:
        async def factory():
            reader, writer = await asyncio.open_connection(cfg.serial.sim_host, cfg.serial.sim_port)
            return TcpByteStream(reader, writer)
    serial_a = SerialLink("A", factory,
                          ack_timeout_s=cfg.serial.link_ack_timeout_ms / 1000,
                          max_retries=cfg.serial.link_max_retries,
                          reopen_interval_s=cfg.serial.reopen_interval_ms / 1000,
                          max_frame=cfg.serial.max_frame_bytes,
                          post=orch.post, record=storage.record)
    links["A"] = serial_a
    links["B"] = tcp_b

    async def start_links():
        for link in links.values():
            await link.start()
        await asyncio.Event().wait()  # keep the task alive; links run their own tasks

    lifecycle = [storage.run, orch.run, start_links]
    if cfg.mqtt.enabled:
        mqtt_bridge = MqttOperatorBridge(cfg.mqtt, orch, bus, storage)
        async def start_mqtt():
            mqtt_bridge.set_loop(asyncio.get_running_loop())
            mqtt_bridge.start()
            try:
                await asyncio.Event().wait()
            finally:
                mqtt_bridge.stop()
        lifecycle.append(start_mqtt)
    return orch, storage, links, bus, lifecycle


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Production Network gateway")
    parser.add_argument("--config", default=str(Path(__file__).resolve().parents[2] / "config" / "gateway.json"))
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"CONFIGURATION ERROR: {exc}", file=sys.stderr)
        return 2
    root = Path(args.config).resolve().parent.parent

    import uvicorn
    from .web.api import create_app

    orch, storage, links, bus, lifecycle = build_system(cfg, root)
    app = create_app(cfg, orch, bus, _resolve(root, cfg.storage.dir) / "batches",
                     root / "web", lifecycle)
    uvicorn.run(app, host=cfg.network.http_host, port=cfg.network.http_port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
