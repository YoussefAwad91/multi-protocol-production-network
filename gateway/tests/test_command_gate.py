import json
import unittest

from production_gateway.command_gate import CommandGate
from production_gateway.security import SecurityLog

PREFIX = "pnet/cmd/"
GOOD_START = {"cmd_id": "C1", "op": "start", "target": 10, "cycle_ms": 500,
              "insp_ms": 300, "N": 5, "K": 2}


class CommandGateTests(unittest.TestCase):
    def setUp(self):
        self.recorded = []
        self.sec = SecurityLog(lambda stream, entry: self.recorded.append((stream, entry)),
                               clock=lambda: 1.0)
        self.gate = CommandGate(topic_prefix=PREFIX, allowed_clients=frozenset({"hmi-1"}),
                                security=self.sec)

    def admit(self, payload, topic=PREFIX + "batch", client="hmi-1"):
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        return self.gate.admit(topic=topic, client_id=client, source_ip="10.0.0.9", raw=raw)

    def reason_of(self, result):
        self.assertIsInstance(result, str)
        entries = [e for s, e in self.recorded if s == "security" and e["security_id"] == result]
        self.assertEqual(len(entries), 1)
        return entries[0]["reason"]

    def test_valid_start_is_admitted(self):
        result = self.admit(GOOD_START)
        self.assertEqual(result.op, "start")
        self.assertEqual(result.params["N"], 5)
        self.assertEqual(self.recorded, [])

    def test_each_rejection_reason_is_logged_with_cross_reference(self):
        cases = {
            "wrong_topic": self.admit(GOOD_START, topic="other/x"),
            "unauthorised_identity": self.admit(GOOD_START, client="intruder"),
            "malformed_json": self.admit(b"{not json"),
            "missing_cmd_id": self.admit({"op": "stop"}),
            "unknown_command": self.admit({"cmd_id": "C9", "op": "format_disk"}),
            "invalid_parameter": self.admit({**GOOD_START, "cmd_id": "C10", "N": 2, "K": 7}),
        }
        for reason, result in cases.items():
            with self.subTest(reason=reason):
                self.assertEqual(self.reason_of(result), reason)
        comm = [e for s, e in self.recorded if s == "comm"]
        self.assertEqual(len(comm), len(cases))
        self.assertTrue(all(c["rejected"] and c["security_ref"].startswith("SEC") for c in comm))

    def test_replay_is_rejected_as_duplicate(self):
        self.assertNotIsInstance(self.admit(GOOD_START), str)
        self.assertEqual(self.reason_of(self.admit(GOOD_START)), "duplicate_cmd_id")

    def test_secrets_in_payload_are_redacted_in_security_log(self):
        self.admit({"cmd_id": "C5", "op": "bogus", "psk_key": "deadbeef"})
        entry = [e for s, e in self.recorded if s == "security"][-1]
        self.assertNotIn("deadbeef", entry["payload_preview"])

    def test_bool_is_not_an_integer_parameter(self):
        self.assertEqual(self.reason_of(self.admit({**GOOD_START, "cmd_id": "C6", "target": True})),
                         "invalid_parameter")

    def test_inspection_can_be_faster_than_production(self):
        payload = {**GOOD_START, "cmd_id": "C8", "cycle_ms": 150, "insp_ms": 20}
        result = self.admit(payload)
        self.assertNotIsInstance(result, str)
        self.assertEqual(result.params["insp_ms"], 20)

    def test_rejected_message_is_not_remembered_as_seen(self):
        self.admit({**GOOD_START, "cmd_id": "C7", "N": 1, "K": 5})  # invalid
        self.assertNotIsInstance(self.admit({**GOOD_START, "cmd_id": "C7"}), str)

    def test_prefix_must_end_with_slash(self):
        with self.assertRaises(ValueError):
            CommandGate(topic_prefix="pnet/cmd", allowed_clients=frozenset(), security=self.sec)


if __name__ == "__main__":
    unittest.main()
