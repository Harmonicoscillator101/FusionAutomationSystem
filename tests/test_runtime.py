import unittest

from backend.energy import runtime
from backend.energy.events import InjectedEvent
from backend.energy.sites import STATIONS


REALISTIC_GROSS = {
    "tokamak-01": 0.802,
    "tokamak-02": 0.039,
    "stellarator-01": 5.619,
    "frc-01": 0.114,
}


class RuntimeTest(unittest.TestCase):
    def setUp(self) -> None:
        runtime._reset_for_tests()

    def test_snapshot_empty_before_tick(self) -> None:
        result = runtime.snapshot()
        self.assertEqual(result["stations"], [])

    def test_step_creates_all_stations(self) -> None:
        runtime.step(0.0, {})
        self.assertEqual(len(runtime.snapshot()["stations"]), 10)

    def test_dwell_accumulates(self) -> None:
        values = []
        for now in [0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5]:
            runtime.step(now, {})
            values.append(runtime.snapshot()["stations"][0]["dwell_seconds"])
        self.assertEqual(values, sorted(values))
        self.assertAlmostEqual(values[-1], 3.5, places=3)

    def test_dwell_resets_on_recovery(self) -> None:
        runtime.step(0.0, {})
        runtime.step(0.5, {})
        runtime.step(1.0, {})
        runtime.step(1.5, {})
        runtime.step(2.0, REALISTIC_GROSS)
        self.assertEqual(runtime.snapshot()["stations"][0]["dwell_seconds"], 0.0)

    def test_steady_state_is_level0(self) -> None:
        for index in range(40):
            runtime.step(index * 0.5, REALISTIC_GROSS)
        result = runtime.snapshot()
        self.assertEqual(result["totals"]["max_level"], 0)
        self.assertEqual(result["totals"]["shortfall_mw"], 0.0)

    def test_generation_loss_escalates_to_level2(self) -> None:
        for index in range(10):
            runtime.step(index * 0.5, REALISTIC_GROSS)
        runtime.inject(InjectedEvent("trip", "device_trip", "station-03", "stellarator-01", 5.0, 20.0, 0.8))
        for index in range(10, 12):
            runtime.step(index * 0.5, REALISTIC_GROSS)
        result = runtime.snapshot()
        self.assertEqual(result["totals"]["max_level"], 2)
        station = next(item for item in result["stations"] if item["id"] == "station-03")
        self.assertIn("shed_load", [item["action"] for item in station["actions"]])

    def test_level_escalation(self) -> None:
        for index in range(10):
            runtime.step(index * 0.5, REALISTIC_GROSS)
        for index in range(10, 14):
            runtime.step(index * 0.5, {})
        result = runtime.snapshot()
        self.assertEqual(result["totals"]["max_level"], 2)
        self.assertIn("shed_load", [item["action"] for item in result["stations"][0]["actions"]])

    def test_events_not_spammed(self) -> None:
        for index in range(20):
            runtime.step(index * 0.5, {})
        self.assertLessEqual(len(runtime.snapshot()["stations"][0]["recent_events"]), 5)

    def test_soc_decreases_under_shortfall(self) -> None:
        runtime.step(0.0, REALISTIC_GROSS)
        runtime.step(0.5, {})
        before = runtime.snapshot()["stations"][0]["soc"]
        runtime.step(1.0, {})
        after = runtime.snapshot()["stations"][0]["soc"]
        self.assertLess(after, before)

    def test_soc_recovers_when_idle(self) -> None:
        runtime.step(0.0, REALISTIC_GROSS)
        runtime.step(0.5, {})
        runtime.step(1.0, {})
        before = runtime.snapshot()["stations"][0]["soc"]
        runtime.step(1.5, REALISTIC_GROSS)
        after = runtime.snapshot()["stations"][0]["soc"]
        self.assertGreater(after, before)
        self.assertLessEqual(after, 1.0)

    def test_step_is_time_deterministic(self) -> None:
        times = [0.0, 0.5, 1.0, 1.5]
        for now in times:
            runtime.step(now, {})
        first = runtime.snapshot()
        runtime._reset_for_tests()
        for now in times:
            runtime.step(now, {})
        self.assertEqual(first, runtime.snapshot())

    def test_inject_device_trip_raises_level2(self) -> None:
        for index in range(10):
            runtime.step(index * 0.5, REALISTIC_GROSS)
        runtime.inject(InjectedEvent("trip", "device_trip", "station-03", "stellarator-01", 5.0, 20.0, 0.8))
        for index in range(10, 12):
            runtime.step(index * 0.5, REALISTIC_GROSS)
        self.assertEqual(runtime.snapshot()["totals"]["max_level"], 2)

    def test_event_expires_and_recovers(self) -> None:
        for index in range(10):
            runtime.step(index * 0.5, REALISTIC_GROSS)
        runtime.inject(InjectedEvent("trip", "device_trip", "station-03", "stellarator-01", 5.0, 2.0, 0.8))
        for index in range(10, 16):
            runtime.step(index * 0.5, REALISTIC_GROSS)
        for index in range(16, 42):
            runtime.step(index * 0.5, REALISTIC_GROSS)
        self.assertEqual(runtime.snapshot()["totals"]["max_level"], 0)

    def test_storage_fault_makes_shortfall(self) -> None:
        runtime.step(0.0, {})
        runtime.step(0.5, {})
        baseline = next(item for item in runtime.snapshot()["stations"] if item["id"] == "station-05")["shortfall_mw"]
        runtime._reset_for_tests()
        runtime.step(0.0, {})
        runtime.inject(InjectedEvent("fault", "storage_fault", "station-05", None, 0.5, 20.0, 0.8))
        runtime.step(0.5, {})
        stations = {station["id"]: station for station in runtime.snapshot()["stations"]}
        self.assertGreater(stations["station-05"]["shortfall_mw"], 0.0)
        self.assertGreater(stations["station-05"]["shortfall_mw"], baseline)

    def test_repeated_events_do_not_ratchet_demand(self) -> None:
        """反复注入不得把合同负荷越抬越高。"""

        for index in range(30):
            runtime.step(index * 0.5, REALISTIC_GROSS)
        baseline = runtime.snapshot()["totals"]["demand_mw"]
        self.assertGreater(baseline, 0.0)
        for round_index in range(12):
            start = 15.0 + round_index * 12.0
            runtime.inject(
                InjectedEvent(
                    f"trip{round_index}", "device_trip", STATIONS[0].id,
                    "tokamak-01", start, 2.0, 0.8,
                )
            )
            for index in range(20):
                runtime.step(start + index * 0.5, REALISTIC_GROSS)
        final = runtime.snapshot()["totals"]["demand_mw"]
        self.assertLess(final, baseline * 1.15)

    def test_small_trip_is_absorbed_by_grid(self) -> None:
        for index in range(6):
            runtime.step(index * 0.5, REALISTIC_GROSS)
        runtime.inject(InjectedEvent("small", "device_trip", "station-01", "tokamak-01", 3.0, 20.0, 0.8))
        for index in range(6, 12):
            runtime.step(index * 0.5, REALISTIC_GROSS)
        result = runtime.snapshot()
        self.assertEqual(result["totals"]["max_level"], 0)
        self.assertGreater(next(item for item in result["stations"] if item["id"] == "station-01")["import_mw"], 0.0)

    def test_dead_stations_are_normal_at_steady_state(self) -> None:
        for index in range(40):
            runtime.step(index * 0.5, REALISTIC_GROSS)
        station = next(item for item in runtime.snapshot()["stations"] if item["id"] == "station-05")
        self.assertEqual(station["level"], 0)
        self.assertGreater(station["import_mw"], 0.0)

    def test_curtailment_appears_when_surplus(self) -> None:
        for index in range(10):
            runtime.step(index * 0.5, REALISTIC_GROSS)
        self.assertGreater(runtime.snapshot()["totals"]["curtailed_mw"], 0.0)


if __name__ == "__main__":
    unittest.main()
