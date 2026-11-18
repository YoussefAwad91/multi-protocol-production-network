"""Command-line runner for the simulators.

    python -m tools.simulators b --host 127.0.0.1 --port 5000 [--inspect-scale 1.0]
    python -m tools.simulators a --port 6001        (gateway config: serial.mode = tcp-sim)
"""

from __future__ import annotations

import argparse
import asyncio
import logging

from .device_a import ProductionStation
from .device_b import InspectionStation


async def _serve_a(port: int, cycle_scale: float) -> None:
    async def handle(reader, writer):
        await ProductionStation(reader, writer, cycle_scale=cycle_scale).serve()

    server = await asyncio.start_server(handle, "127.0.0.1", port)
    print(f"simulated ESP32 A listening on 127.0.0.1:{port}")
    async with server:
        await server.serve_forever()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="device", required=True)
    pb = sub.add_parser("b")
    pb.add_argument("--host", default="127.0.0.1")
    pb.add_argument("--port", type=int, default=5000)
    pb.add_argument("--inspect-scale", type=float, default=1.0)
    pa = sub.add_parser("a")
    pa.add_argument("--port", type=int, default=6001)
    pa.add_argument("--cycle-scale", type=float, default=1.0)
    args = parser.parse_args()
    if args.device == "b":
        station = InspectionStation(inspect_scale=args.inspect_scale)
        asyncio.run(station.run_forever(args.host, args.port))
    else:
        asyncio.run(_serve_a(args.port, args.cycle_scale))


if __name__ == "__main__":
    main()
