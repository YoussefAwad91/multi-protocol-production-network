import json
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from production_gateway.core.config import load_config  # noqa: E402
from production_gateway.main import build_system  # noqa: E402
from production_gateway.links.modbus_link import ModbusInspectionLink  # noqa: E402
from production_gateway.links.mqtt_link import MqttInspectionLink  # noqa: E402
from production_gateway.links.serial_link import SerialLink  # noqa: E402
from production_gateway.links.tcp_link import TcpInspectionLink  # noqa: E402
from production_gateway.links.udp_link import UdpInspectionLink  # noqa: E402
from production_gateway.web.api import TransportRequest, create_app  # noqa: E402

CONFIG = Path(__file__).resolve().parents[2] / "config" / "gateway.json"


class ProductionTransportSelectionTests(unittest.TestCase):
    def test_gateway_builds_each_b_transport_and_keeps_a_serial(self):
        base = load_config(CONFIG)
        expected = {
            "tcp": TcpInspectionLink,
            "udp": UdpInspectionLink,
            "mqtt": MqttInspectionLink,
            "modbus": ModbusInspectionLink,
        }
        for transport, link_type in expected.items():
            with self.subTest(transport=transport), tempfile.TemporaryDirectory() as temp:
                cfg = replace(base, network=replace(base.network, b_transport=transport))
                orch, _storage, links, _bus, _lifecycle = build_system(cfg, Path(temp))
                self.assertIsInstance(links["A"], SerialLink)
                self.assertEqual(links["A"].name, "A")
                self.assertIsInstance(links["B"], link_type)
                self.assertEqual(orch.current_transport, transport)


class RuntimeTransportSwitchTests(unittest.IsolatedAsyncioTestCase):
    async def test_transport_api_forwards_modbus_host(self):
        cfg = load_config(CONFIG)
        with tempfile.TemporaryDirectory() as temp:
            orch, _storage, _links, bus, _lifecycle = build_system(cfg, Path(temp))
            calls = []

            async def capture_call(op, params=None):
                calls.append((op, params))
                return {"status": "switching"}

            orch.call = capture_call
            app = create_app(
                cfg, orch, bus, Path(temp) / "batches", Path(temp) / "web", []
            )
            route = next(
                route for route in app.routes
                if getattr(route, "path", None) == "/api/network/transport"
            )
            result = await route.endpoint(TransportRequest(
                transport="modbus", modbus_host="192.168.137.42"
            ))

            self.assertEqual(result, {"status": "switching"})
            self.assertEqual(calls, [("transport", {
                "transport": "modbus",
                "modbus_host": "192.168.137.42",
            })])

    async def test_switch_replaces_gateway_link_and_persists_config(self):
        base = load_config(CONFIG)
        cfg = replace(
            base,
            network=replace(base.network, bind_ip="127.0.0.1", udp_port=0),
        )
        with tempfile.TemporaryDirectory() as temp:
            config_path = Path(temp) / "gateway.json"
            config_path.write_text(CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
            orch, _storage, links, _bus, _lifecycle = build_system(
                cfg, Path(temp), config_path
            )
            await orch.transport_manager.switch("udp")
            try:
                self.assertIsInstance(links["B"], UdpInspectionLink)
                self.assertEqual(orch.transport_manager.current, "udp")
                saved = json.loads(config_path.read_text(encoding="utf-8"))
                self.assertEqual(saved["network"]["b_transport"], "udp")
            finally:
                await links["B"].stop()


if __name__ == "__main__":
    unittest.main()
