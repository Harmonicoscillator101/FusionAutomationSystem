import unittest

from backend.energy.events import (
    InjectedEvent,
    generation_factor,
    load_factor,
    net_factor,
    storage_available,
    summarize,
    validate,
)


def event(kind: str, station: str = "station-01", device: str | None = None, started: float = 0.0, duration: float = 10.0, magnitude: float = 0.5) -> InjectedEvent:
    return InjectedEvent("event", kind, station, device, started, duration, magnitude)


class EventsTest(unittest.TestCase):
    def test_validate_rejects_unknown_kind(self) -> None:
        with self.assertRaises(ValueError):
            validate("station-01", None, "meteor", 0.5)

    def test_validate_rejects_unknown_station(self) -> None:
        with self.assertRaises(ValueError):
            validate("station-99", None, "line_limit", 0.5)

    def test_validate_device_trip_needs_device(self) -> None:
        with self.assertRaises(ValueError):
            validate("station-01", None, "device_trip", 0.8)

    def test_validate_device_trip_wrong_station(self) -> None:
        with self.assertRaises(ValueError):
            validate("station-03", "tokamak-01", "device_trip", 0.8)

    def test_generation_factor_no_event(self) -> None:
        self.assertEqual(generation_factor([], 1.0, "station-01"), (1.0, set()))

    def test_generation_factor_fuel_interrupt(self) -> None:
        factor, cut = generation_factor([event("fuel_interrupt", magnitude=0.8)], 1.0, "station-01")
        self.assertAlmostEqual(factor, 0.2)
        self.assertEqual(cut, set())

    def test_generation_factor_multiplicative(self) -> None:
        events = [event("fuel_interrupt", magnitude=0.8), event("fuel_interrupt", magnitude=0.8)]
        self.assertAlmostEqual(generation_factor(events, 1.0, "station-01")[0], 0.04, places=3)

    def test_generation_factor_expired(self) -> None:
        self.assertEqual(generation_factor([event("fuel_interrupt", duration=5.0)], 6.0, "station-01")[0], 1.0)

    def test_device_trip_cuts_only_target(self) -> None:
        factor, cut = generation_factor([event("device_trip", device="tokamak-01")], 1.0, "station-01")
        self.assertEqual(factor, 1.0)
        self.assertEqual(cut, {"tokamak-01"})

    def test_load_factor_and_net_factor(self) -> None:
        self.assertEqual(load_factor([event("load_surge", magnitude=0.4)], 1.0, "station-01"), 1.4)
        self.assertEqual(net_factor([event("line_limit", magnitude=0.5)], 1.0, "station-01"), 0.5)

    def test_repeated_magnitudes_do_not_multiply(self) -> None:
        """两次 0.5 必须还是 1.5 倍，不能累乘成 2.25 倍。"""

        events = [event("load_surge", magnitude=0.5), event("load_surge", magnitude=0.5)]
        self.assertEqual(load_factor(events, 1.0, "station-01"), 1.5)
        limits = [event("line_limit", magnitude=0.5), event("line_limit", magnitude=0.3)]
        self.assertEqual(net_factor(limits, 1.0, "station-01"), 0.5)

    def test_storage_available_false_on_fault(self) -> None:
        fault = event("storage_fault", duration=5.0)
        self.assertFalse(storage_available([fault], 1.0, "station-01"))
        self.assertTrue(storage_available([fault], 6.0, "station-01"))

    def test_summarize_sorted_and_rounded(self) -> None:
        events = [event("line_limit", started=2.0, duration=5.555), event("load_surge", started=1.0, duration=5.555)]
        result = summarize(events, 1.111)
        self.assertEqual([item["kind"] for item in result], ["load_surge", "line_limit"])
        self.assertEqual(result[0]["remaining_seconds"], 5.444)


if __name__ == "__main__":
    unittest.main()
