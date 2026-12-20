import unittest

from backend.demo import read_supply
from backend.main import app


class SupplyApiTest(unittest.TestCase):
    def test_legacy_lines_route_is_not_mounted(self) -> None:
        paths = set()
        for route in app.routes:
            nested = getattr(getattr(route, "original_router", None), "routes", (route,))
            paths.update(item.path for item in nested if hasattr(item, "path"))
        self.assertNotIn("/api/network/lines", paths)

    def test_supply_payload_has_single_city_and_virtual_grid_point(self) -> None:
        payload = read_supply()
        self.assertEqual(payload["virtual_grid_point"]["name"], "虚拟并网点")
        self.assertEqual(payload["city"]["name"], "示范城市")
        self.assertIn("devices", payload)


if __name__ == "__main__":
    unittest.main()
