"""Unit tests for state machine, queue, reliability, configuration and counters."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from production_gateway.core.batch import BatchParams, ValidationError  # noqa: E402
from production_gateway.core.config import ConfigError, load_config  # noqa: E402
from production_gateway.core.counters import IdAllocator  # noqa: E402
from production_gateway.core.queue import InspectionQueue, QueueFull  # noqa: E402
from production_gateway.core.reliability import ReliableChannel  # noqa: E402
from production_gateway.core.state import InvalidTransition, SystemState, check_transition  # noqa: E402

CONFIG = Path(__file__).resolve().parents[2] / "config" / "gateway.json"


class StateTests(unittest.TestCase):
    def test_allowed_and_forbidden_transitions(self):
        check_transition(SystemState.IDLE, SystemState.RUNNING)
        check_transition(SystemState.RUNNING, SystemState.PAUSED)
        check_transition(SystemState.FAULT, SystemState.PAUSED)
        with self.assertRaises(InvalidTransition):
            check_transition(SystemState.IDLE, SystemState.PAUSED)
        with self.assertRaises(InvalidTransition):
            check_transition(SystemState.IDLE, SystemState.FAULT)


class QueueTests(unittest.TestCase):
    class Item:
        def __init__(self, pid, status="QUEUED"):
            self.pid, self.status = pid, status

    def test_capacity_and_fifo(self):
        q = InspectionQueue(2)
        q.push(self.Item("P000001"))
        q.push(self.Item("P000002"))
        self.assertTrue(q.is_full)
        with self.assertRaises(QueueFull):
            q.push(self.Item("P000003"))
        self.assertEqual(q.next_queued().pid, "P000001")

    def test_dispatched_items_are_skipped_until_removed(self):
        q = InspectionQueue(3)
        first = self.Item("P000001", status="DISPATCHED")
        q.push(first)
        q.push(self.Item("P000002"))
        self.assertEqual(q.next_queued().pid, "P000002")
        q.remove("P000001")
        self.assertEqual(len(q), 1)


class ReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.ch = ReliableChannel("B")

    def test_happy_path(self):
        self.ch.track("M1", "job", {}, now=0.0, ack_timeout_s=1, max_retries=2,
                      completion_timeout_s=5, context={"jid": "J000001"})
        self.assertEqual(self.ch.on_delivered("M1", 0.1).kind, "delivered")
        self.assertEqual(self.ch.on_accepted("M1", True, "", 0.2).kind, "accepted")
        self.assertEqual(self.ch.on_completed("M1").kind, "completed")
        self.assertEqual(len(self.ch), 0)

    def test_missing_delivery_retries_then_fails(self):
        self.ch.track("M1", "job", {}, now=0.0, ack_timeout_s=1, max_retries=2, completion_timeout_s=5)
        self.assertEqual([o.kind for o in self.ch.poll(1.0)], ["resend"])
        self.assertEqual([o.kind for o in self.ch.poll(2.0)], ["resend"])
        outcomes = self.ch.poll(3.0)
        self.assertEqual((outcomes[0].kind, outcomes[0].reason), ("failed", "NO_DELIVERY"))

    def test_missing_acceptance_reports_no_ack(self):
        self.ch.track("M1", "cfg", {}, now=0.0, ack_timeout_s=1, max_retries=0, completion_timeout_s=5)
        self.ch.on_delivered("M1", 0.5)
        outcome = self.ch.poll(1.6)[0]
        self.assertEqual((outcome.kind, outcome.reason), ("failed", "NO_ACK"))

    def test_completion_timeout_is_not_retried(self):
        self.ch.track("M1", "job", {}, now=0.0, ack_timeout_s=1, max_retries=3, completion_timeout_s=2)
        self.ch.on_delivered("M1", 0.1)
        self.ch.on_accepted("M1", True, "", 0.2)
        outcome = self.ch.poll(2.5)[0]
        self.assertEqual((outcome.kind, outcome.reason), ("failed", "NO_COMPLETION"))

    def test_refusal_is_a_confirmed_answer_not_retried(self):
        self.ch.track("M1", "job", {}, now=0.0, ack_timeout_s=1, max_retries=3, completion_timeout_s=2)
        outcome = self.ch.on_accepted("M1", False, "BUSY", 0.1)
        self.assertEqual((outcome.kind, outcome.reason), ("refused", "BUSY"))
        self.assertEqual(self.ch.poll(10.0), [])

    def test_late_or_duplicate_result_is_unknown(self):
        self.assertEqual(self.ch.on_completed("M9").kind, "unknown")

    def test_disconnect_drops_everything(self):
        self.ch.track("M1", "job", {}, now=0.0, ack_timeout_s=1, max_retries=1, completion_timeout_s=2)
        dropped = self.ch.drop_all()
        self.assertEqual([p.kind for p in dropped], ["job"])
        self.assertEqual(self.ch.poll(100.0), [])


class ConfigTests(unittest.TestCase):
    def _write(self, data):
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        json.dump(data, handle)
        handle.close()
        return handle.name

    def test_shipped_config_is_valid(self):
        cfg = load_config(CONFIG)
        self.assertEqual(cfg.network.tcp_port, 5000)
        self.assertEqual(cfg.network.udp_port, 5001)
        self.assertEqual(cfg.serial.baud, 115200)
        self.assertEqual(cfg.network.b_transport, "tcp")
        self.assertEqual(cfg.mqtt.username, "mct431-gateway")

    def test_out_of_range_value_names_the_key(self):
        raw = json.loads(CONFIG.read_text(encoding="utf-8"))
        raw["queue"]["capacity"] = 0
        with self.assertRaisesRegex(ConfigError, "queue.capacity"):
            load_config(self._write(raw))

    def test_unknown_and_missing_keys_rejected(self):
        raw = json.loads(CONFIG.read_text(encoding="utf-8"))
        raw["tcp"]["typo"] = 1
        with self.assertRaisesRegex(ConfigError, "unknown key 'tcp.typo'"):
            load_config(self._write(raw))
        raw = json.loads(CONFIG.read_text(encoding="utf-8"))
        del raw["timing"]["tick_ms"]
        with self.assertRaisesRegex(ConfigError, "missing key 'timing.tick_ms'"):
            load_config(self._write(raw))

    def test_examiner_parameters_not_allowed_in_config(self):
        raw = json.loads(CONFIG.read_text(encoding="utf-8"))
        raw["queue"]["N"] = 3
        with self.assertRaisesRegex(ConfigError, "examiner parameter"):
            load_config(self._write(raw))

    def test_bool_is_not_an_integer(self):
        raw = json.loads(CONFIG.read_text(encoding="utf-8"))
        raw["queue"]["capacity"] = True
        with self.assertRaises(ConfigError):
            load_config(self._write(raw))

    def test_udp_is_a_supported_b_transport(self):
        raw = json.loads(CONFIG.read_text(encoding="utf-8"))
        raw["network"]["b_transport"] = "udp"
        self.assertEqual(load_config(self._write(raw)).network.b_transport, "udp")


class BatchParamTests(unittest.TestCase):
    def test_all_fields_required(self):
        with self.assertRaises(ValidationError):
            BatchParams.from_mapping({"target": 3, "cycle_ms": 100, "insp_ms": 100, "N": 4})

    def test_k_must_be_below_n(self):
        with self.assertRaises(ValidationError):
            BatchParams.from_mapping({"target": 3, "cycle_ms": 100, "insp_ms": 100, "N": 4, "K": 4})

    def test_valid(self):
        bp = BatchParams.from_mapping({"target": 3, "cycle_ms": 100, "insp_ms": 100, "N": 4, "K": 3})
        self.assertEqual(bp.N, 4)

    def test_inspection_can_be_faster_than_production(self):
        bp = BatchParams.from_mapping({"target": 3, "cycle_ms": 100, "insp_ms": 20, "N": 4, "K": 3})
        self.assertEqual(bp.insp_ms, 20)


class CounterTests(unittest.TestCase):
    def test_counters_survive_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "counters.json"
            first = IdAllocator(path)
            self.assertEqual(first.allocate("P", 5), 1)
            self.assertEqual(first.allocate("J"), 1)
            second = IdAllocator(path)  # simulated restart
            self.assertEqual(second.allocate("P"), 6)
            self.assertEqual(second.allocate("J"), 2)


if __name__ == "__main__":
    unittest.main()
