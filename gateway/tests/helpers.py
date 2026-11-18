"""Test support: makes the gateway importable and builds a fully wired system in-process."""

from __future__ import annotations

import asyncio
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

GATEWAY_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = GATEWAY_ROOT.parent
if str(GATEWAY_ROOT) not in sys.path:
    sys.path.insert(0, str(GATEWAY_ROOT))

from production_gateway.core.config import load_config  # noqa: E402
from production_gateway.main import build_system  # noqa: E402
from tools.simulators.device_a import ProductionStation  # noqa: E402
from tools.simulators.device_b import InspectionStation  # noqa: E402

CONFIG_PATH = PROJECT_ROOT / "config" / "gateway.json"


async def wait_until(predicate, timeout: float = 10.0, step: float = 0.02) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(step)


class SystemHarness:
    """Gateway + simulated ESP32 A (over a socket standing in for USB) + simulated ESP32 B."""

    def __init__(self) -> None:
        self.tasks: list[asyncio.Task] = []
        self.server: asyncio.base_events.Server | None = None
        self.sim_b: InspectionStation | None = None
        self.sim_b_task: asyncio.Task | None = None

    async def start(self, *, capacity: int = 5, ack_timeout_ms: int = 300, margin_ms: int = 1500,
                    inspect_scale: float = 1.0, drop_ack: int = 0, drop_rcpt: int = 0,
                    cycle_scale: float = 1.0) -> "SystemHarness":
        self.stations_a: list[ProductionStation] = []

        async def handle_a(reader, writer):
            station = ProductionStation(reader, writer, cycle_scale=cycle_scale)
            self.stations_a.append(station)
            await station.serve()

        self.server = await asyncio.start_server(handle_a, "127.0.0.1", 0)
        sim_port = self.server.sockets[0].getsockname()[1]

        base = load_config(CONFIG_PATH)
        cfg = replace(
            base,
            network=replace(base.network, bind_ip="127.0.0.1", tcp_port=0),
            serial=replace(base.serial, mode="tcp-sim", sim_host="127.0.0.1", sim_port=sim_port,
                           link_ack_timeout_ms=150),
            queue=replace(base.queue, capacity=capacity),
            reliability=replace(base.reliability, ack_timeout_ms=ack_timeout_ms,
                                completion_margin_ms=margin_ms, cmd_completion_ms=1000,
                                requeue_backoff_ms=100),
            timing=replace(base.timing, tick_ms=20, hb_timeout_ms=3000, metrics_interval_ms=200),
        )
        self.tmp = tempfile.mkdtemp(prefix="production-network-test-")
        self.orch, self.storage, self.links, self.bus, lifecycle = build_system(cfg, Path(self.tmp))
        self.events = self.bus.subscribe()
        self.tasks = [asyncio.create_task(factory()) for factory in lifecycle]
        b_link = self.links["B"]
        await wait_until(lambda: b_link._server is not None)
        self.sim_b = InspectionStation(inspect_scale=inspect_scale, drop_ack=drop_ack,
                                       drop_rcpt=drop_rcpt)
        self.sim_b_task = asyncio.create_task(self.sim_b.run_forever("127.0.0.1", b_link.port))
        await wait_until(lambda: self.orch.devices["A"].connected and self.orch.devices["B"].connected)
        return self

    async def wait_for_report(self, timeout: float = 20.0) -> dict:
        await wait_until(lambda: self.orch.batch is None and self.orch.last_report is not None
                         and self.orch.state.value == "Idle", timeout=timeout)
        return self.orch.last_report

    def drain_events(self) -> list[dict]:
        out = []
        while not self.events.empty():
            out.append(self.events.get_nowait())
        return out

    async def stop(self) -> None:
        for task in [self.sim_b_task, *self.tasks]:
            if task:
                task.cancel()
        for link in self.links.values():
            await link.stop()
        if self.server:
            self.server.close()
        await asyncio.gather(*[t for t in [self.sim_b_task, *self.tasks] if t],
                             return_exceptions=True)
