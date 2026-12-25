"""Tests for rejected-command logging. Run from gateway/:  python -m unittest tests.test_security -v"""

import json
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from production_gateway.security import SecurityLog, parse_cmd_id, redact  # noqa: E402
from production_gateway.mqtt_operator import MqttOperatorBridge  # noqa: E402
from production_gateway.storage import Storage  # noqa: E402


class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.entries = []
        self.log = SecurityLog(lambda stream, e: self.entries.append((stream, e)), clock=lambda: 100.0)

    def test_rejection_writes_security_and_comm_cross_reference(self):
        raw = b'{"cmd_id":"C1","type":"set_rule","N":4,"K":1}'
        sid = self.log.reject(reason="unauthorised_identity", topic="cmd/b",
                              client_id="intruder", source_ip="10.0.0.9", raw=raw)
        streams = [s for s, _ in self.entries]
        self.assertEqual(streams, ["security", "comm"])
        sec = self.entries[0][1]
        self.assertEqual(sec["security_id"], sid)
        self.assertEqual(sec["cmd_id"], "C1")
        self.assertEqual(len(sec["payload_sha256"]), 64)
        comm = self.entries[1][1]
        self.assertTrue(comm["rejected"])
        self.assertEqual(comm["security_ref"], sid)

    def test_secrets_are_redacted(self):
        raw = b'{"cmd_id":"C2","password":"hunter2","psk_key":"abcd1234"}'
        self.log.reject(reason="malformed_json", topic="cmd/b", client_id=None, source_ip=None, raw=raw)
        preview = self.entries[0][1]["payload_preview"]
        self.assertNotIn("hunter2", preview)
        self.assertNotIn("abcd1234", preview)
        self.assertIn("***", preview)

    def test_malformed_payload_has_no_cmd_id(self):
        self.log.reject(reason="malformed_json", topic="cmd/b", client_id=None, source_ip=None, raw=b"{not json")
        self.assertIsNone(self.entries[0][1]["cmd_id"])

    def test_preview_is_truncated(self):
        raw = ("x" * 1000).encode()
        self.log.reject(reason="unknown_command", topic="cmd/b", client_id=None, source_ip=None, raw=raw)
        self.assertLessEqual(len(self.entries[0][1]["payload_preview"]), 256 + len("...[truncated]"))

    def test_unknown_reason_rejected(self):
        with self.assertRaises(ValueError):
            self.log.reject(reason="because", topic="t", client_id=None, source_ip=None, raw=b"")

    def test_parse_cmd_id_handles_non_dict(self):
        self.assertIsNone(parse_cmd_id(b"[1,2]"))
        self.assertEqual(parse_cmd_id(json.dumps({"cmd_id": "Z"}).encode()), "Z")

    def test_security_stream_is_persisted(self):
        async def exercise(root):
            storage = Storage(root)
            writer = asyncio.create_task(storage.run())
            storage.record("security", {
                "security_id": "SEC000001",
                "reason": "malformed_json",
            })
            await storage.drain()
            writer.cancel()
            try:
                await writer
            except asyncio.CancelledError:
                pass

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(exercise(Path(tmp)))
            lines = (Path(tmp) / "security.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            entry = json.loads(lines[0])
            self.assertEqual(entry["security_id"], "SEC000001")
            self.assertEqual(entry["reason"], "malformed_json")


class MqttOperatorBridgeTests(unittest.TestCase):
    def test_start_requires_event_loop_to_be_set_first(self):
        bridge = MqttOperatorBridge(
            SimpleNamespace(),
            orch=object(),
            bus=object(),
            storage=SimpleNamespace(record=lambda *_args: None),
        )
        with self.assertRaisesRegex(RuntimeError, "loop is not set"):
            bridge.start()


if __name__ == "__main__":
    unittest.main()
