"""Gateway entry point: wires storage, links, orchestrator and HTTP/WebSocket together.

Run:  python -m production_gateway --config ../config/gateway.json
Relative paths in the configuration are resolved against the project root,
which is the parent directory of the config/ folder.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from .core.config import ConfigError, GatewayConfig, load_config
from .core.counters import IdAllocator
from .core.events import EventBus
from .links.serial_link import PySerialStream, SerialLink, TcpByteStream
from .links.tcp_link import TcpInspectionLink
from .links.mqtt_link import MqttInspectionLink
from .links.modbus_link import ModbusInspectionLink
from .links.udp_link import UdpInspectionLink
from .orchestrator import Orchestrator
from .storage import Storage
from .mqtt_operator import MqttOperatorBridge
from .links.base import DeviceLink


def _resolve(root: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (root / path)


def _make_b_link(transport: str, cfg: GatewayConfig, post, record,
                 modbus_host: str | None = None) -> DeviceLink:
    if transport == "tcp":
        return TcpInspectionLink("B", cfg.network.bind_ip, cfg.network.tcp_port,
                                 cfg.tcp.max_frame_bytes, post, record)
    if transport == "udp":
        return UdpInspectionLink("B", cfg.network.bind_ip, cfg.network.udp_port, post, record)
    if transport == "mqtt":
        return MqttInspectionLink("B", cfg.network.mqtt_host, cfg.network.mqtt_port,
                                  cfg.network.mqtt_command_topic, cfg.network.mqtt_status_topic,
                                  post, record)
    if transport == "modbus":
        return ModbusInspectionLink("B", modbus_host or cfg.network.modbus_host, cfg.network.modbus_port,
                                    cfg.network.modbus_unit_id, post, record)
    raise ValueError(f"unsupported ESP32 B transport: {transport}")


class BTransportManager:
    def __init__(self, cfg: GatewayConfig, links: dict[str, DeviceLink],
                 config_path: Path | None, post, record, bus: EventBus) -> None:
        self.cfg = cfg
        self.links = links
        self.config_path = config_path
        self.post = post
        self.record = record
        self.bus = bus
        self.current = cfg.network.b_transport
        self.modbus_host = cfg.network.modbus_host
        self._lock = asyncio.Lock()

    async def switch(self, transport: str, modbus_host: str | None = None) -> None:
        async with self._lock:
            if transport == self.current:
                return
            if transport == "modbus" and modbus_host:
                self.modbus_host = modbus_host
            await asyncio.sleep(1.7)
            old = self.links["B"]
            await old.stop()
            new = _make_b_link(transport, self.cfg, self.post, self.record, self.modbus_host)
            self.links["B"] = new
            try:
                await new.start()
            except (OSError, ConnectionError, RuntimeError, ValueError):
                await new.stop()
                raise
            self.current = transport
            try:
                self._persist()
            except (OSError, KeyError, json.JSONDecodeError) as exc:
                self.bus.publish("transport.persistence_failed", {
                    "transport": transport, "detail": str(exc)
                })
                self.record("diag", {
                    "kind": "transport_config_persist_failed",
                    "transport": transport,
                    "error": str(exc),
                })

    def _persist(self) -> None:
        if self.config_path is None:
            return
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        config["network"]["b_transport"] = self.current
        config["network"]["modbus_host"] = self.modbus_host
        temporary = self.config_path.with_suffix(self.config_path.suffix + ".tmp")
        try:
            temporary.write_text(
                json.dumps(config, indent=2, ensure_ascii=True) + "\n", encoding="utf-8"
            )
            temporary.replace(self.config_path)
        finally:
            if temporary.exists():
                try:
                    temporary.unlink()
                except FileNotFoundError:
                    pass


def build_system(cfg: GatewayConfig, root: Path, config_path: Path | None = None):
    """Create every component. Returns (orchestrator, storage, links, bus, lifecycle)."""
    storage_dir = _resolve(root, cfg.storage.dir)
    storage = Storage(storage_dir)
    counters = IdAllocator(storage_dir / "state" / "counters.json")
    bus = EventBus(storage)
    links: dict[str, DeviceLink] = {}
    orch = Orchestrator(cfg, counters, links, bus, storage)

    link_b = _make_b_link(cfg.network.b_transport, cfg, orch.post, storage.record)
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
    links["B"] = link_b
    transport_manager = BTransportManager(
        cfg, links, config_path, orch.post, storage.record, bus
    )
    orch.set_transport_manager(transport_manager)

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

    orch, storage, links, bus, lifecycle = build_system(
        cfg, root, Path(args.config).resolve()
    )
    app = create_app(cfg, orch, bus, _resolve(root, cfg.storage.dir) / "batches",
                     root / "web", lifecycle)
    uvicorn.run(app, host=cfg.network.http_host, port=cfg.network.http_port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
