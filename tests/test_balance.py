import math
import unittest

from backend.energy.balance import (
    autonomous_actions,
    city_load_mw,
    classify_level,
    dispatch_metrics,
    dispatch_storage,
    shed_load_mw,
)


class BalanceTest(unittest.TestCase):
    def test_city_load_bounds(self) -> None:
        values = [city_load_mw(100.0, elapsed) for elapsed in range(0, 172801, 600)]
        self.assertTrue(all(85.0 <= value <= 115.0 for value in values))

    def test_city_load_deterministic(self) -> None:
        self.assertEqual(city_load_mw(100.0, 12345.0), city_load_mw(100.0, 12345.0))

    def test_storage_no_need(self) -> None:
        result = dispatch_storage(0.7, 100.0, 20.0, -5.0, 1.0)
        self.assertEqual(result["delivered_mw"], 0.0)
        self.assertEqual(result["new_soc"], 0.7)

    def test_storage_power_capped(self) -> None:
        result = dispatch_storage(1.0, 100.0, 20.0, 50.0, 1.0)
        self.assertEqual(result["delivered_mw"], 20.0)

    def test_storage_energy_capped(self) -> None:
        # 1 小时（3600 s）内可用能量 0.1 × 100 = 10 MWh，功率上限 1000 MW 不构成约束
        result = dispatch_storage(0.1, 100.0, 1000.0, 1000.0, 3600.0)
        self.assertEqual(result["delivered_mw"], 10.0)

    def test_storage_seconds_not_hours(self) -> None:
        # 0.5 秒只应扣掉极少能量，不能把“秒”当“小时”用
        result = dispatch_storage(1.0, 0.54, 1.08, 5.0, 0.5)
        self.assertGreater(result["new_soc"], 0.99)

    def test_storage_exhausted(self) -> None:
        result = dispatch_storage(0.1, 0.01, 1000.0, 1000.0, 1.0)
        self.assertTrue(result["exhausted"])
        self.assertEqual(result["new_soc"], 0.0)

    def test_storage_zero_capacity(self) -> None:
        result = dispatch_storage(0.5, 0.0, 1000.0, 1000.0, 1.0)
        self.assertEqual(result["delivered_mw"], 0.0)
        self.assertEqual(result["new_soc"], 0.5)

    def test_metrics_shortfall_non_negative(self) -> None:
        large_gap = dispatch_metrics(0.0, 100.0, 0.1, 10.0, 1.0, 1.0)
        small_gap = dispatch_metrics(99.0, 100.0, 1.0, 100.0, 20.0, 1.0)
        self.assertGreater(large_gap["shortfall_mw"], 0.0)
        self.assertEqual(small_gap["shortfall_mw"], 0.0)
        self.assertEqual(math.copysign(1, small_gap["shortfall_mw"]), 1.0)

    def test_level2_shortfall(self) -> None:
        result = classify_level(18.0, 100.0, 0.8, 1.5)
        self.assertEqual(result["level"], 2)
        self.assertTrue(result["escalate"])

    def test_level1_needs_dwell(self) -> None:
        self.assertEqual(classify_level(8.0, 100.0, 0.8, 2.0)["level"], 0)
        self.assertEqual(classify_level(8.0, 100.0, 0.8, 3.5)["level"], 1)

    def test_level2_soc_floor(self) -> None:
        self.assertEqual(classify_level(0.0, 100.0, 0.10, 1.2)["level"], 0)
        result = classify_level(0.0, 100.0, 0.10, 3.5)
        self.assertEqual(result["level"], 1)
        self.assertTrue(any("reserve_exhausted" in reason for reason in result["reasons"]))

    def test_soc_floor_with_shortfall_is_level2(self) -> None:
        result = classify_level(5.0, 100.0, 0.10, 1.2)
        self.assertEqual(result["level"], 2)

    def test_zero_demand_safe(self) -> None:
        result = classify_level(0.0, 0.0, 0.1, 10.0)
        self.assertEqual(result["level"], 0)

    def test_actions_by_level(self) -> None:
        self.assertEqual(autonomous_actions(0, 10.0, "宁波"), [])
        level1 = autonomous_actions(1, 10.0, "宁波")
        self.assertEqual([item["action"] for item in level1], ["alert"])
        level2 = autonomous_actions(2, 10.0, "宁波")
        self.assertEqual(
            [item["action"] for item in level2],
            ["shed_load", "storage_max_discharge", "notify_supervisor"],
        )
        self.assertIn("先斩后奏", level2[0]["note"])

    def test_shed_load_bounds(self) -> None:
        with self.assertRaises(ValueError):
            shed_load_mw(10.0, 0.0)
        with self.assertRaises(ValueError):
            shed_load_mw(10.0, 1.5)
        self.assertEqual(shed_load_mw(0.0), 0.0)


if __name__ == "__main__":
    unittest.main()
