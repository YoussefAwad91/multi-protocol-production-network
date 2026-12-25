import csv
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmark.analyze_archive import collect_runs, _raw_summary, _raw_metadata


class BenchmarkArchiveTests(unittest.TestCase):
    def test_archive_deduplicates_raw_hashes_and_keeps_canonical_summary(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "benchmark_results"
            canonical = root / "canonical"
            supplemental = root / "supplemental"
            for folder in (canonical, supplemental):
                (folder / "raw").mkdir(parents=True)
            name = "tcp_none_p16_r50_rep1.csv"
            raw = (
                "protocol,repetition,seq,t_send_s,rtt_ms,status\n"
                "tcp,1,0,0.0,2.0,ok\n"
                "tcp,1,1,0.02,4.0,ok\n"
            )
            for folder in (canonical, supplemental):
                (folder / "raw" / name).write_text(raw, encoding="utf-8")
                with (folder / "summary.csv").open("w", newline="", encoding="utf-8") as handle:
                    writer = csv.DictWriter(
                        handle,
                        fieldnames=(
                            "protocol", "fault", "payload_len", "rate_req_hz",
                            "repetition", "test_id", "sent", "valid", "success_rate",
                            "rtt_median_ms", "rtt_p95_ms", "goodput_Bps", "recovery_s",
                            "raw_file",
                        ),
                    )
                    writer.writeheader()
                    writer.writerow({
                        "protocol": "tcp", "fault": "none", "payload_len": 16,
                        "rate_req_hz": 50, "repetition": 1, "test_id": 7, "sent": 2,
                        "valid": 2, "success_rate": 1, "rtt_median_ms": 3,
                        "rtt_p95_ms": 3.9, "goodput_Bps": 700, "recovery_s": "",
                        "raw_file": f"raw/{name}",
                    })

            records, inventory, counts = collect_runs(root, canonical)

            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["_scope"], "canonical")
            self.assertEqual(len(inventory), 1)
            self.assertEqual(inventory[0]["copies"], 2)
            self.assertEqual(counts["duplicate_raw_copies"], 1)

    def test_raw_only_run_derives_success_and_latency_without_fabricating_goodput(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "udp_omit_p64_r10_rep2.csv"
            path.write_text(
                "protocol,repetition,seq,t_send_s,rtt_ms,status\n"
                "udp,2,0,0.0,5.0,ok\n"
                "udp,2,1,0.1,,missing\n"
                "udp,2,2,0.2,7.0,ok\n",
                encoding="utf-8",
            )

            result = _raw_summary(
                path,
                _raw_metadata(path),
                "test-hash",
                "supplemental",
                Path(temp),
            )

            self.assertEqual(result["sent"], 3)
            self.assertEqual(result["valid"], 2)
            self.assertAlmostEqual(result["success_rate"], 2 / 3)
            self.assertEqual(result["err_missing"], 1)
            self.assertEqual(result["rtt_median_ms"], 6)
            self.assertIsNone(result["goodput_Bps"])


if __name__ == "__main__":
    unittest.main()
