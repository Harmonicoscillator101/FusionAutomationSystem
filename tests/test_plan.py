import unittest

from backend.energy import plan, runtime
from backend.energy.events import InjectedEvent
from backend.energy.routes import read_plan, read_storage_profile, station_configs, update_storage_profile
from backend.energy.routes import StorageProfileRequest


GROSS = {"tokamak-01": 0.802, "tokamak-02": 0.039, "stellarator-01": 5.619, "frc-01": 0.114}


class StorageProfileTest(unittest.TestCase):
    def setUp(self) -> None:
        runtime._reset_for_tests()

    def test_default_profile_is_half_hour(self) -> None:
        payload = read_storage_profile()
        self.assertEqual(payload["profile"], "demo30")
        self.assertEqual(payload["hours"], 0.5)
        self.assertEqual(len(payload["options"]), 2)

    def test_switch_scales_energy_not_soc(self) -> None:
        for index in range(10):
            runtime.step(index * 0.5, GROSS)
        before = {row["id"]: row for row in runtime.snapshot()["stations"]}
        update_storage_profile(StorageProfileRequest(profile="real2h"))
        after = {row["id"]: row for row in runtime.snapshot()["stations"]}
        self.assertAlmostEqual(after["station-03"]["soc"], before["station-03"]["soc"], places=3)
        self.assertAlmostEqual(
            after["station-03"]["storage_energy_mwh"], before["station-03"]["storage_energy_mwh"] * 4, places=2
        )

    def test_unknown_profile_rejected(self) -> None:
        with self.assertRaises(Exception):
            update_storage_profile(StorageProfileRequest(profile="forever"))

    def test_station_configs_follow_profile(self) -> None:
        before = {row["id"]: row for row in station_configs()}
        update_storage_profile(StorageProfileRequest(profile="real2h"))
        after = {row["id"]: row for row in station_configs()}
        self.assertAlmostEqual(after["station-03"]["storage_energy_mwh"], before["station-03"]["storage_energy_mwh"] * 4, places=2)


class PlanPayloadTest(unittest.TestCase):
    def setUp(self) -> None:
        runtime._reset_for_tests()

    def _warm(self, ticks: int = 20) -> None:
        for index in range(ticks):
            runtime.step(index * 0.5, GROSS)

    def test_plan_has_three_stages(self) -> None:
        self._warm()
        payload = read_plan()
        self.assertEqual([stage["key"] for stage in payload["stages"]], ["pre", "during", "post"])
        self.assertTrue(all(stage["items"] for stage in payload["stages"]))
        self.assertIn("apply_policy", payload)
        self.assertIn("/api/plan/apply", payload["apply_policy"])

    def test_plan_reports_breaker_state(self) -> None:
        self._warm()
        runtime.inject(InjectedEvent("e1", "device_trip", "station-03", "stellarator-01", 10.0, 60.0, 0.8))
        for index in range(20, 40):
            runtime.step(index * 0.5, GROSS)
        payload = read_plan()
        text = " ".join(item["text"] for item in payload["stages"][1]["items"])
        self.assertIn("成都", text)
        self.assertGreaterEqual(payload["max_level"], 1)

    def test_plan_items_cite_evidence(self) -> None:
        self._warm()
        balance = runtime.snapshot()
        payload = plan.build_plan(balance, [])
        for stage in payload["stages"]:
            for item in stage["items"]:
                self.assertTrue(item["evidence"])
                self.assertIn(item["severity"], {"info", "warn", "alarm"})


if __name__ == "__main__":
    unittest.main()