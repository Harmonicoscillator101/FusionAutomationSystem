import unittest

from backend.energy import frequency


ONLINE = {"stellarator-01": 5.618, "frc-01": 0.114}


class FrequencyTest(unittest.TestCase):
    def test_inertia_weights_online_units(self) -> None:
        h_sys, base = frequency.system_inertia(ONLINE)
        self.assertGreater(h_sys, 2.0)
        self.assertLess(h_sys, 5.0)
        self.assertEqual(base, frequency.SYSTEM_BASE_MVA)
        only_grid, _ = frequency.system_inertia({})
        self.assertAlmostEqual(only_grid, frequency.GRID_EQUIVALENT_H, places=3)

    def test_steady_state_stays_at_nominal(self) -> None:
        state = frequency.FrequencyState()
        for _ in range(20):
            state = frequency.step(state, 0.0, ONLINE, 0.0, 0.5)
        self.assertAlmostEqual(state.hz, 50.0, delta=0.01)
        self.assertEqual(frequency.classify(state)["level"], 0)

    def test_deficit_lowers_frequency_and_records_nadir(self) -> None:
        state = frequency.FrequencyState()
        for _ in range(4):
            state = frequency.step(state, -5.0, ONLINE, 0.0, 0.5)
        self.assertLess(state.hz, 50.0)
        self.assertLess(state.rocof_hz_s, 0.0)
        self.assertLess(state.nadir_hz, 50.0)
        self.assertGreater(frequency.classify(state)["level"], 0)

    def test_storage_headroom_arrests_dip(self) -> None:
        """同样的缺额，有储能快速频率响应时最低点明显更高。"""

        without = frequency.FrequencyState()
        with_ffr = frequency.FrequencyState()
        for _ in range(6):
            without = frequency.step(without, -3.0, ONLINE, 0.0, 0.5)
            with_ffr = frequency.step(with_ffr, -3.0, ONLINE, 8.0, 0.5)
        self.assertGreater(with_ffr.nadir_hz, without.nadir_hz)

    def test_level_two_on_deep_dip(self) -> None:
        state = frequency.FrequencyState(hz=49.42, nadir_hz=49.42)
        self.assertEqual(frequency.classify(state)["level"], 2)

    def test_level_one_on_rocof(self) -> None:
        state = frequency.FrequencyState(hz=49.95, rocof_hz_s=-0.9, nadir_hz=49.95)
        self.assertEqual(frequency.classify(state)["level"], 1)

    def test_agc_pulls_back_towards_nominal(self) -> None:
        state = frequency.FrequencyState(hz=49.90, nadir_hz=49.90)
        for _ in range(40):
            state = frequency.step(state, 0.0, ONLINE, 0.0, 0.5)
        self.assertGreater(state.hz, 49.90)

    def test_snapshot_has_required_fields(self) -> None:
        state = frequency.FrequencyState()
        payload = frequency.snapshot(state, -1.0, ONLINE, 1.08)
        for key in ("hz", "rocof_hz_s", "inertia_h", "base_mva", "nadir_hz", "ffr_mw", "level", "reasons"):
            self.assertIn(key, payload)
        self.assertEqual(payload["nominal_hz"], 50.0)


if __name__ == "__main__":
    unittest.main()