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
        for asset in ("/static/module-nav.css", "/static/supply/page.css", "/static/supply/page.js"):
            self.assertIn(asset, content)

    def test_network_html_has_required_ids(self) -> None:
        content = (ROOT / "web" / "network.html").read_text(encoding="utf-8")
        for element_id in (
            "supply-diagram", "supply-devices", "supply-total", "vpp-supply",
            "city-demand", "city-detail", "supply-note",
        ):
            self.assertIn(f'id="{element_id}"', content)

    def test_network_html_uses_shared_title_layout(self) -> None:
        content = (ROOT / "web" / "network.html").read_text(encoding="utf-8")
        self.assertIn('class="module-title"', content)

    def test_network_page_fetches_supply_data(self) -> None:
        script = (ROOT / "web" / "static" / "supply" / "page.js").read_text(encoding="utf-8")
        self.assertIn('fetch("/api/demo/supply"', script)
        self.assertIn("虚拟并网点", (ROOT / "web" / "network.html").read_text(encoding="utf-8"))

    def test_energy_and_network_templates_stay_in_sync(self) -> None:
        energy = (ROOT / "web" / "energy.html").read_bytes()
        network = (ROOT / "web" / "network.html").read_bytes()
        self.assertEqual(energy, network)

    def test_china_outline_asset_is_bundled(self) -> None:
        geo = ROOT / "web" / "static" / "geo" / "china.js"
        self.assertTrue(geo.exists())
        text = geo.read_text(encoding="utf-8")
        self.assertIn("export const CHINA", text)
        self.assertGreater(len(text), 30000, "省级边界点太少，可能被误删")


if __name__ == "__main__":
    unittest.main()
