import unittest
from pathlib import Path

from backend.main import app


ROOT = Path(__file__).resolve().parents[1]


class NetworkPageTest(unittest.TestCase):
    def test_network_route_registered(self) -> None:
        routes = []
        for route in app.routes:
            included = getattr(route, "original_router", None)
            routes.extend(getattr(included, "routes", getattr(route, "routes", [route])))
        self.assertTrue(any(route.path == "/network" and "GET" in route.methods for route in routes))

    def test_network_html_exists(self) -> None:
        page = ROOT / "web" / "network.html"
        self.assertTrue(page.exists())
        self.assertGreater(page.stat().st_size, 1500)

    def test_network_html_references_assets(self) -> None:
        content = (ROOT / "web" / "network.html").read_text(encoding="utf-8")
        for asset in ("/static/base.css", "/static/network/page.css", "/static/network/page.js"):
            self.assertIn(asset, content)

    def test_network_html_has_required_ids(self) -> None:
        content = (ROOT / "web" / "network.html").read_text(encoding="utf-8")
        for element_id in ("grid-map", "map-lines", "map-nodes", "station-list", "net-curtail", "view-toggle", "map-note"):
            self.assertIn(f'id="{element_id}"', content)


if __name__ == "__main__":
    unittest.main()
