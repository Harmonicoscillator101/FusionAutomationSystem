import unittest
from unittest.mock import patch

from backend import digital_twin
from backend.energy.routes import build_network_payload, network
from backend.energy.sites import STATIONS
from backend.main import app


class NetworkApiTest(unittest.TestCase):
    def test_network_uses_instantaneous_telemetry(self) -> None:
        with patch.object(digital_twin, "states", {}):
            payload = network(stations=5)

        devices = {row["id"]: row for row in payload["devices"]}
        self.assertEqual(devices["tokamak-01"]["phase"], "idle")
        self.assertEqual(devices["tokamak-01"]["gross_mw"], 0.0)
        self.assertGreater(devices["stellarator-01"]["gross_mw"], 0.0)

    def test_payload_shape(self) -> None:
        payload = build_network_payload(5, {"tokamak-01": 100.0})
        self.assertEqual(set(payload), {"query", "devices", "unassigned_devices", "network", "totals", "updated_at"})
        self.assertEqual(payload["unassigned_devices"], [])
        self.assertEqual(payload["totals"], payload["network"]["totals"])

    def test_payload_station_count(self) -> None:
        gross = {"tokamak-01": 100.0}
        self.assertEqual(len(build_network_payload(5, gross)["network"]["stations"]), 5)
        self.assertEqual(len(build_network_payload(6, gross)["network"]["stations"]), 6)
        with self.assertRaises(ValueError):
            build_network_payload(7, gross)

    def test_no_duplicate_station(self) -> None:
        stations = build_network_payload(6, {})["network"]["stations"]
        self.assertEqual(len({station["id"] for station in stations}), 6)

    def test_devices_rounding(self) -> None:
        payload = build_network_payload(5, {"tokamak-01": 123.4567})
        self.assertEqual(payload["devices"][0]["gross_mw"], 123.457)

    def test_unknown_device_excluded(self) -> None:
        payload = build_network_payload(5, {"不存在的装置": 10.0})
        self.assertNotIn("不存在的装置", {device["id"] for device in payload["devices"]})

    def test_payload_uses_balance_net_mw(self) -> None:
        """同一响应里的 network 与 balance 不得对同一站给出两个净出力。"""

        balance = {"stations": [{"id": station.id, "net_mw": 0.0, "shortfall_mw": 1.5} for station in STATIONS]}
        payload = build_network_payload(6, {"tokamak-01": 100.0}, balance)
        for row in payload["network"]["stations"]:
            self.assertEqual(row["net_mw"], 0.0)
            self.assertEqual(row["shortfall_mw"], 1.5)

    def test_route_registered(self) -> None:
        routes = {}
        for route in app.routes:
            included_router = getattr(route, "original_router", None)
            nested_routes = getattr(included_router, "routes", None)
            if nested_routes is None:
                nested_routes = getattr(route, "routes", (route,))
            for nested_route in nested_routes:
                if hasattr(nested_route, "path"):
                    routes[nested_route.path] = nested_route
        self.assertIn("/api/network", routes)
        self.assertIn("/api/network/stations", routes)
        self.assertIn("GET", routes["/api/network"].methods)


if __name__ == "__main__":
    unittest.main()
