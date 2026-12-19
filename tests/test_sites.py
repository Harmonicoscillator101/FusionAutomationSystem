import unittest

from backend.energy.sites import (
    STATIONS,
    Station,
    network_snapshot,
    select_stations,
    station_net_mw,
)


class SitesTest(unittest.TestCase):
    def test_net_fraction_applied(self) -> None:
        station = Station("test", "测试聚变电站", "测试市", ("device",), 0.9, 0.0)
        self.assertEqual(station_net_mw(station, {"device": 100.0}), 90.0)

    def test_station_without_devices_is_zero(self) -> None:
        station = Station("test", "测试聚变电站", "测试市", (), 0.9, 0.0)
        self.assertEqual(station_net_mw(station, {"other": 100.0}), 0.0)

    def test_unknown_device_ignored(self) -> None:
        station = Station("test", "测试聚变电站", "测试市", ("device",), 0.9, 0.0)
        self.assertEqual(station_net_mw(station, {"device": 10.0, "other": 1000.0}), 9.0)

    def test_negative_input_clamped(self) -> None:
        station = Station("test", "测试聚变电站", "测试市", ("device",), 0.9, 0.0)
        self.assertEqual(station_net_mw(station, {"device": -50.0}), 0.0)

    def test_totals_are_consistent(self) -> None:
        snapshot = network_snapshot({"tokamak-01": 100.0, "tokamak-02": 50.25, "unknown": 9.0})
        totals = snapshot["totals"]
        self.assertLessEqual(abs(totals["gross_mw"] - totals["net_mw"] - totals["loss_mw"]), 0.002)

    def test_select_stations_bounds(self) -> None:
        with self.assertRaises(ValueError):
            select_stations(4)
        with self.assertRaises(ValueError):
            select_stations(7)
        self.assertEqual(len(select_stations(5)), 5)
        self.assertEqual(len(select_stations(6)), 6)

    def test_stations_config_valid(self) -> None:
        expected_devices = {"tokamak-01", "tokamak-02", "stellarator-01", "frc-01"}
        memberships = [device for station in STATIONS for device in station.devices]
        self.assertEqual(set(memberships), expected_devices)
        self.assertEqual(len(memberships), len(expected_devices))
        self.assertTrue(all(0.0 < station.net_fraction <= 1.0 for station in STATIONS))
        self.assertTrue(any(not station.devices for station in STATIONS))

    def test_snapshot_order_stable(self) -> None:
        gross = {"tokamak-01": 12.5, "frc-01": 7.25}
        first = network_snapshot(gross)
        second = network_snapshot(gross)
        self.assertEqual(first, second)
        self.assertEqual(first["stations"][0]["id"], STATIONS[0].id)

    def test_city_load_configuration(self) -> None:
        self.assertEqual(next(station for station in STATIONS if station.id == "station-03").city_load_mw, 3.60)
        self.assertAlmostEqual(sum(station.city_load_mw for station in STATIONS), 4.69, places=6)
        import_only = [station.city for station in STATIONS if not station.devices]
        self.assertEqual(sorted(import_only), sorted(["深圳", "武汉"]))


if __name__ == "__main__":
    unittest.main()
