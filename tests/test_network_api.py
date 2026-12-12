import unittest
from unittest.mock import patch

from backend.energy.routes import build_network_payload, current_device_gross_mw
from backend.energy.sites import STATIONS
from backend.main import app


class NetworkApiTest(unittest.TestCase):
    def test_network_uses_instantaneous_telemetry(self) -> None:
        frames = [
            {"device": {"id": "tokamak-01"}, "phase": "idle", "outputs": {"gross_electric_mwe": 0.0}},
            {"device": {"id": "stellarator-01"}, "phase": "steady", "outputs": {"gross_electric_mwe": 5.6}},
        ]
        with patch("backend.energy.routes.sample_telemetry", return_value={"devices": frames}) as sample:
            gross = current_device_gross_mw()

        sample.assert_called_once_with(None)
        self.assertEqual(gross, {"tokamak-01": 0.0, "stellarator-01": 5.6})

    def test_payload_shape(self) -> None:
        payload = build_network_payload(5, {"tokamak-01": 100.0})
        self.assertEqual(set(payload), {"query", "devices", "network", "totals", "updated_at"})
        self.assertEqual(payload["totals"], payload["network"]["totals"])

    def test_payload_station_count(self) -> None:
        gross = {"tokamak-01": 100.0}
        self.assertEqual(len(build_network_payload(5, gross)["network"]["stations"]), 5)
        self.assertEqual(len(build_network_payload(10, gross)["network"]["stations"]), 10)

    def test_no_duplicate_station(self) -> None:
        stations = build_network_payload(10, {})["network"]["stations"]
        self.assertEqual(len({station["id"] for station in stations}), 10)

    def test_devices_rounding(self) -> None:
        payload = build_network_payload(5, {"tokamak-01": 123.4567})
        self.assertEqual(payload["devices"][0]["gross_mw"], 123.457)

    def test_unknown_device_excluded(self) -> None:
        payload = build_network_payload(5, {"不存在的装置": 10.0})
        self.assertNotIn("不存在的装置", {device["id"] for device in payload["devices"]})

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
