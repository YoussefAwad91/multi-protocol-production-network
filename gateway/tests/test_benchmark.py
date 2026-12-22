"""Tests for the benchmark harness. Run from gateway/:  python -m unittest tests.test_benchmark -v"""

import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmark import echo_server, record, stats  # noqa: E402
from benchmark.faults import FaultPlan  # noqa: E402
from benchmark.run_benchmark import main as bench_main  # noqa: E402
from benchmark.runner import run_condition, run_disconnect_test  # noqa: E402
from benchmark.transports import TcpAdapter, UdpAdapter  # noqa: E402


class RecordTests(unittest.TestCase):
    def test_roundtrip_ok(self):
        for size in record.ALLOWED_PAYLOAD_LENGTHS:
            f = record.encode(0x0102, 9, size)
            self.assertEqual(record.validate(f, 0x0102, 9, size), record.OK)
            self.assertEqual(len(f), 8 + size + 2)

    def test_header_is_big_endian(self):
        f = record.encode(0x0102, 0x0A0B0C0D, 16)
        self.assertEqual(f[:2], b"\x01\x02")
        self.assertEqual(f[2:6], b"\x0a\x0b\x0c\x0d")
        self.assertEqual(f[6:8], b"\x00\x10")

    def test_payload_pattern(self):
        f = record.encode(1, 250, 16)
        self.assertEqual(f[8], 250)
        self.assertEqual(f[9], 251)
        self.assertEqual(f[16], (250 + 8) % 256)

    def test_detects_each_failure(self):
        f = bytearray(record.encode(7, 3, 64))
        self.assertEqual(record.validate(bytes(f[:-1]), 7, 3, 64), record.SHORT)
        self.assertEqual(record.validate(bytes(f), 8, 3, 64), record.WRONG_TEST)
        self.assertEqual(record.validate(bytes(f), 7, 4, 64), record.WRONG_SEQ)
        self.assertEqual(record.validate(bytes(f), 7, 3, 16), record.WRONG_LEN)
        g = bytearray(f)
        g[10] ^= 0x01
        self.assertEqual(record.validate(bytes(g), 7, 3, 64), record.CORRUPT)

    def test_invalid_sizes_rejected(self):
        with self.assertRaises(ValueError):
            record.encode(1, 0, 32)


class StatsTests(unittest.TestCase):
    def test_percentile_linear(self):
        self.assertAlmostEqual(stats.percentile([1, 2, 3, 4], 50), 2.5)
        self.assertAlmostEqual(stats.percentile([1, 2, 3, 4, 5], 95), 4.8)

    def test_jitter_is_mean_abs_consecutive_difference(self):
        self.assertAlmostEqual(stats.jitter([1.0, 3.0, 2.0]), 1.5)

    def test_summary_keys_and_rates(self):
        s = stats.summarize([2.0, 4.0], sent=4, valid=2, unique_payload_bytes=32,
                            duration_s=2.0, errors={"missing": 2})
        self.assertEqual(s["success_rate"], 0.5)
        self.assertEqual(s["goodput_Bps"], 16.0)
        self.assertEqual(s["err_missing"], 2)
        self.assertEqual(s["rtt_median_ms"], 3.0)


class FaultTests(unittest.TestCase):
    def test_omit_duplicate_corrupt(self):
        frame = record.encode(5, 19, 16)
        self.assertEqual(FaultPlan("omit", 20).transform(frame, 19), [])
        self.assertEqual(FaultPlan("duplicate", 20).transform(frame, 19), [frame, frame])
        (bad,) = FaultPlan("corrupt", 20).transform(frame, 19)
        self.assertEqual(record.validate(bad, 5, 19, 16), record.CORRUPT)
        self.assertEqual(FaultPlan("omit", 20).transform(frame, 18), [frame])

    def test_invalid_plan(self):
        with self.assertRaises(ValueError):
            FaultPlan("explode", 5)
        with self.assertRaises(ValueError):
            FaultPlan("omit", 0)


class LoopbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tcp_srv, cls.tcp_port = echo_server.start("tcp")
        cls.udp_srv, cls.udp_port = echo_server.start("udp")

    @classmethod
    def tearDownClass(cls):
        for srv in (cls.tcp_srv, cls.udp_srv):
            srv.shutdown()
            srv.server_close()

    def _run(self, adapter, **kw):
        adapter.open()
        try:
            return run_condition(adapter, test_id=0x0AB, payload_len=64, messages=60,
                                 rate_hz=0, deadline_ms=500, protocol="x", **kw)
        finally:
            adapter.close()

    def test_tcp_clean_run_all_valid(self):
        res = self._run(TcpAdapter("127.0.0.1", self.tcp_port))
        self.assertEqual(res.summary["valid"], 60)
        self.assertEqual(res.summary["success_rate"], 1.0)
        self.assertEqual(res.summary["err_missing"], 0)
        self.assertEqual(res.summary["goodput_Bps"] > 0, True)
        self.assertEqual(len(res.rows), 60)

    def test_udp_clean_run_all_valid(self):
        res = self._run(UdpAdapter("127.0.0.1", self.udp_port))
        self.assertEqual(res.summary["valid"], 60)

    def test_omit_is_counted_as_missing(self):
        res = self._run(TcpAdapter("127.0.0.1", self.tcp_port), fault=FaultPlan("omit", 10))
        self.assertEqual(res.summary["err_missing"], 6)
        self.assertEqual(res.summary["valid"], 54)

    def test_duplicate_is_counted(self):
        res = self._run(TcpAdapter("127.0.0.1", self.tcp_port), fault=FaultPlan("duplicate", 10))
        self.assertEqual(res.summary["valid"], 60)
        self.assertEqual(res.summary["err_duplicate"], 6)

    def test_corrupt_is_counted(self):
        res = self._run(TcpAdapter("127.0.0.1", self.tcp_port), fault=FaultPlan("corrupt", 10))
        self.assertEqual(res.summary["err_corrupt"], 6)
        self.assertEqual(res.summary["valid"], 54)

    def test_disconnect_recovers_and_reports_recovery_time(self):
        adapter = TcpAdapter("127.0.0.1", self.tcp_port)
        res = run_disconnect_test(adapter, test_id=0x123, payload_len=16, messages=40,
                                  at_message=20, deadline_ms=500, max_wait_s=5)
        adapter.close()
        self.assertEqual(res.summary["valid"], 40)
        self.assertIsNotNone(res.summary["recovery_s"])
        self.assertLess(res.summary["recovery_s"], 5)

    def test_cli_loopback_smoke_writes_outputs(self):
        cfg_path = Path(__file__).resolve().parents[2] / "config" / "benchmark.json"
        cfg = json.loads(cfg_path.read_text())
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            rc = bench_main(["--config", str(cfg_path),
                             "--loopback", "--protocols", "tcp", "udp", "--messages", "12", "--reps", "1",
                             "--out", str(out)])
            self.assertEqual(rc, 0)
            with (out / "summary.csv").open(newline="") as fh:
                rows = list(csv.DictReader(fh))
            # tcp and udp: (none + 3 faults) x sizes x rates x 1 rep, plus one disconnect run on tcp
            per_proto = 4 * len(cfg["payload_sizes"]) * len(cfg["rates_hz"])
            self.assertEqual(len(rows), 2 * per_proto + 1)
            self.assertTrue((out / "manifest.json").exists())
            self.assertTrue(any(r["fault"] == "disconnect" for r in rows))


if __name__ == "__main__":
    unittest.main()
