import asyncio
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from production_gateway.mqtt_operator import BRIDGE_PASSWORD_ENV, MqttOperatorBridge


class _Bus:
    def subscribe(self):
        return asyncio.Queue()


class MqttOperatorAuthenticationTests(unittest.TestCase):
    def make_bridge(self):
        cfg = SimpleNamespace(
            username="mct431-gateway",
            command_prefix="mct431/op/cmd/",
            allowed_client_ids=("operator-1",),
            host="127.0.0.1",
            port=1883,
            status_topic="mct431/op/status",
        )
        return MqttOperatorBridge(cfg, object(), _Bus(), SimpleNamespace(record=lambda *_: None))

    def test_bridge_authenticates_to_broker_before_connecting(self):
        bridge = self.make_bridge()
        bridge.set_loop(asyncio.new_event_loop())
        with (
            patch.dict(os.environ, {BRIDGE_PASSWORD_ENV: "test-bridge-password"}),
            patch("paho.mqtt.client.Client") as client_factory,
            patch(
                "production_gateway.mqtt_operator.asyncio.run_coroutine_threadsafe",
                side_effect=lambda coro, _loop: coro.close(),
            ),
        ):
            bridge.start()
            client = client_factory.return_value
            self.assertLess(
                client.method_calls.index(
                    call.username_pw_set("mct431-gateway", "test-bridge-password")
                ),
                client.method_calls.index(
                    call.connect("127.0.0.1", 1883, keepalive=30)
                ),
            )
            bridge.stop()
        bridge.loop.close()

    def test_bridge_requires_a_password_instead_of_connecting_anonymously(self):
        bridge = self.make_bridge()
        bridge.set_loop(asyncio.new_event_loop())
        with patch.dict(os.environ, {BRIDGE_PASSWORD_ENV: ""}), patch(
            "paho.mqtt.client.Client"
        ) as client_factory:
            with self.assertRaisesRegex(RuntimeError, BRIDGE_PASSWORD_ENV):
                bridge.start()
            client_factory.assert_not_called()
        bridge.loop.close()


if __name__ == "__main__":
    unittest.main()
