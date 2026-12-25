"""End-to-end tests: real gateway, real sockets, simulated ESP32 A and B.

Each test starts its own system, runs a scenario, then tears it down.
"""

import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.helpers import SystemHarness, wait_until  # noqa: E402
from tools.simulators.device_b import InspectionStation  # noqa: E402
from production_gateway.protocol.rule import evaluate  # noqa: E402

PARAMS = {"target": 6, "cycle_ms": 60, "insp_ms": 60, "N": 3, "K": 1}


def expected_verdict(pid: str, n: int, k: int) -> str:
    return evaluate(int(pid[1:]), n, k)["verdict"]


class FakeWriter:
    def __init__(self):
        self.sent = []

    def write(self, data):
        self.sent.append(data)

    def close(self):
        pass


class E2ETests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.h = None

    async def asyncTearDown(self):
        if self.h:
            await self.h.stop()

    async def test_complete_batch_reconciles_with_device_verdicts(self):
        self.h = await SystemHarness().start()
        status = await self.h.orch.call("start", dict(PARAMS))
        self.assertTrue(status["batch_id"].startswith("B"))
        report = await self.h.wait_for_report()
        self.assertEqual(report["status"], "COMPLETE")
        self.assertEqual(report["produced"], PARAMS["target"])
        self.assertTrue(report["reconciled"])
        self.assertEqual(report["accepted"] + report["rejected"], PARAMS["target"])
        for part in report["parts"]:
            self.assertEqual(part["status"], expected_verdict(part["pid"], PARAMS["N"], PARAMS["K"]))
        self.assertEqual(sorted(self.h.sim_b.executions), sorted(p["jid"] for p in report["parts"]))

    async def test_batch_report_is_written_to_disk(self):
        self.h = await SystemHarness().start()
        await self.h.orch.call("start", dict(PARAMS))
        report = await self.h.wait_for_report()
        await self.h.storage.drain()
        path = self.h.storage.root / "batches" / f"{report['batch_id']}.json"
        self.assertTrue(path.is_file())

    async def test_invalid_parameters_rejected_before_any_device_traffic(self):
        self.h = await SystemHarness().start()
        from production_gateway.orchestrator import ApiError
        with self.assertRaises(ApiError) as ctx:
            await self.h.orch.call("start", {"target": 3, "cycle_ms": 100, "insp_ms": 100, "N": 4, "K": 9})
        self.assertEqual(ctx.exception.status, 422)
        self.assertEqual(self.h.orch.state.value, "Idle")

    async def test_transport_change_is_rejected_during_a_batch(self):
        self.h = await SystemHarness().start()
        await self.h.orch.call("start", dict(PARAMS, target=50))
        from production_gateway.orchestrator import ApiError
        with self.assertRaises(ApiError) as ctx:
            await self.h.orch.call("transport", {"transport": "udp"})
        self.assertEqual(ctx.exception.status, 409)
        self.assertIsNone(self.h.orch.pending_transport)

    async def test_modbus_transport_requires_board_address(self):
        self.h = await SystemHarness().start()
        from production_gateway.orchestrator import ApiError
        with self.assertRaises(ApiError) as ctx:
            await self.h.orch.call("transport", {"transport": "modbus"})
        self.assertEqual(ctx.exception.status, 422)

    async def test_pause_stops_production_and_resume_completes(self):
        self.h = await SystemHarness().start()
        await self.h.orch.call("start", dict(PARAMS, cycle_ms=120, insp_ms=80))
        await wait_until(lambda: self.h.orch.batch.produced >= 2)
        await self.h.orch.call("pause")
        self.assertEqual(self.h.orch.state.value, "Paused")
        await asyncio.sleep(0.8)
        frozen = self.h.orch.batch.produced
        await asyncio.sleep(0.4)
        self.assertEqual(self.h.orch.batch.produced, frozen, "production must stop while paused")
        await self.h.orch.call("resume")
        report = await self.h.wait_for_report()
        self.assertEqual(report["status"], "COMPLETE")
        self.assertTrue(report["reconciled"])

    async def test_queue_saturation_blocks_production_without_fault(self):
        self.h = await SystemHarness().start(capacity=2)
        await self.h.orch.call("start", dict(PARAMS, cycle_ms=50, insp_ms=200, target=5))
        max_len = 0
        saw_backpressure = False
        while self.h.orch.batch is not None or self.h.orch.last_report is None:
            max_len = max(max_len, len(self.h.orch.queue))
            for event in self.h.drain_events():
                if event["type"] == "backpressure" and event["data"].get("active"):
                    saw_backpressure = True
            if self.h.orch.last_report is not None and self.h.orch.batch is None:
                break
            await asyncio.sleep(0.02)
        report = self.h.orch.last_report
        self.assertEqual(report["status"], "COMPLETE")
        self.assertLessEqual(max_len, 2)
        self.assertTrue(saw_backpressure)
        self.assertEqual(report["faults"], [])

    async def test_backpressure_clears_when_inspection_frees_queue_slot(self):
        self.h = await SystemHarness().start(capacity=1)
        await self.h.orch.call("start", dict(PARAMS, cycle_ms=50, insp_ms=1200, target=2))
        await wait_until(lambda: self.h.orch.snapshot()["backpressure"])
        await wait_until(
            lambda: self.h.orch.batch is not None
            and self.h.orch.batch.accepted + self.h.orch.batch.rejected >= 1
        )
        self.assertFalse(self.h.orch.snapshot()["backpressure"])
        report = await self.h.wait_for_report(timeout=10)
        self.assertEqual(report["status"], "COMPLETE")
        self.assertEqual(report["faults"], [])

    async def test_inspection_faster_than_production_keeps_queue_near_empty(self):
        self.h = await SystemHarness().start(capacity=5)
        await self.h.orch.call("start", dict(PARAMS, cycle_ms=150, insp_ms=50, target=4))
        max_len = 0
        while self.h.orch.last_report is None or self.h.orch.batch is not None:
            max_len = max(max_len, len(self.h.orch.queue))
            await asyncio.sleep(0.02)
            if self.h.orch.last_report is not None:
                break
        report = await self.h.wait_for_report()
        self.assertEqual(report["status"], "COMPLETE")
        self.assertLessEqual(max_len, 1)

    async def test_silent_device_is_retried_without_double_execution(self):
        self.h = await SystemHarness().start(ack_timeout_ms=200)
        self.h.sim_b.drop_all = 3  # first configuration: delivery, acceptance and result all lost
        await self.h.orch.call("start", dict(PARAMS, target=3))
        report = await self.h.wait_for_report()
        self.assertEqual(report["status"], "COMPLETE")
        self.assertEqual(len(self.h.sim_b.executions), 3, "each job must execute exactly once")
        self.assertGreaterEqual(self.h.orch.metrics["retries"], 1)
        self.assertEqual(report["faults"], [])

    async def test_inspection_timeout_enters_fault_then_stop_closes_batch(self):
        self.h = await SystemHarness().start(margin_ms=200, inspect_scale=20)
        await self.h.orch.call("start", dict(PARAMS, insp_ms=100, target=2))
        await wait_until(lambda: self.h.orch.state.value == "Fault", timeout=10)
        self.assertEqual(self.h.orch.fault["code"], "INSPECTION_TIMEOUT")
        await self.h.orch.call("stop")
        await wait_until(lambda: self.h.orch.state.value == "Idle", timeout=15)
        self.assertEqual(self.h.orch.last_report["status"], "STOPPED")
        self.assertTrue(self.h.orch.last_report["reconciled"])

    async def test_device_disconnect_pauses_then_auto_resumes(self):
        self.h = await SystemHarness().start()
        await self.h.orch.call("start", dict(PARAMS, cycle_ms=100, insp_ms=80, target=5))
        await wait_until(lambda: self.h.orch.batch.produced >= 1)
        self.h.sim_b._writer.close()
        await wait_until(lambda: self.h.orch.state.value == "Paused", timeout=5)
        self.assertEqual(self.h.orch.pause_reason, "disconnect")
        report = await self.h.wait_for_report(timeout=30)
        self.assertEqual(report["status"], "COMPLETE")
        self.assertTrue(report["reconciled"])
        types = [e["type"] for e in self.h.drain_events()]
        self.assertIn("device.status", types)

    async def test_stop_cancels_queued_parts_and_reconciles(self):
        self.h = await SystemHarness().start(capacity=5)
        await self.h.orch.call("start", dict(PARAMS, cycle_ms=50, insp_ms=300, target=6))
        await wait_until(lambda: len(self.h.orch.queue) >= 2)
        await self.h.orch.call("stop")
        await wait_until(lambda: self.h.orch.state.value == "Idle", timeout=15)
        report = self.h.orch.last_report
        self.assertEqual(report["status"], "STOPPED")
        self.assertGreaterEqual(report["cancelled"], 1)
        self.assertTrue(report["reconciled"])


class DeviceDedupeTests(unittest.IsolatedAsyncioTestCase):
    """Duplicate suppression on the simulated ESP32 B, without a network."""

    async def test_duplicate_job_is_executed_once_and_result_is_replayed(self):
        station = InspectionStation(session="B-T", inspect_scale=1.0)
        station._writer = FakeWriter()
        station._on_cfg({"mid": "M0001-000001", "cid": "C000001", "N": 3, "K": 0, "insp_ms": 50})
        job = {"mid": "M0001-000002", "jid": "J000001", "pid": "P000002"}
        station._on_job(job)
        station._on_job(dict(job))  # retransmission, same identifiers
        await asyncio.sleep(0.15)
        station._on_job(dict(job))  # late duplicate after completion
        self.assertEqual(station.executions, ["J000001"])
        results = [m for m in station._writer.sent if b'"t":"res"' in m and b'"jid":"J000001"' in m]
        self.assertEqual(len(results), 2, "original result plus one replay")

    async def test_same_identifier_with_different_content_is_a_conflict(self):
        station = InspectionStation(session="B-T")
        station._writer = FakeWriter()
        station._on_cfg({"mid": "M0001-000001", "cid": "C000001", "N": 3, "K": 0, "insp_ms": 50})
        station._on_job({"mid": "M0001-000002", "jid": "J000009", "pid": "P000002"})
        station._on_job({"mid": "M0001-000003", "jid": "J000009", "pid": "P000005"})
        self.assertIn(b"IDCONFLICT", b"".join(station._writer.sent))


if __name__ == "__main__":
    unittest.main()
