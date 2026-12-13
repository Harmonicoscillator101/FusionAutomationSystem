import unittest
from pathlib import Path

from backend.main import app


ROOT = Path(__file__).resolve().parents[1]


class EnergyPageTest(unittest.TestCase):
    def test_energy_route_registered(self) -> None:
        routes = []
        for route in app.routes:
            included = getattr(route, "original_router", None)
            routes.extend(getattr(included, "routes", getattr(route, "routes", [route])))
        self.assertTrue(any(route.path == "/energy" and "GET" in route.methods for route in routes))

    def test_energy_html_exists(self) -> None:
        page = ROOT / "web" / "energy.html"
        self.assertTrue(page.exists())
        self.assertGreater(page.stat().st_size, 1000)

    def test_energy_html_references_assets(self) -> None:
        content = (ROOT / "web" / "energy.html").read_text(encoding="utf-8")
        for asset in ("/static/base.css", "/static/energy/page.css", "/static/energy/page.js"):
            self.assertIn(asset, content)

    def test_energy_html_has_required_ids(self) -> None:
        content = (ROOT / "web" / "energy.html").read_text(encoding="utf-8")
        for element_id in ("station-rows", "shortfall-chart", "inject-kind", "inject-submit", "event-list"):
            self.assertIn(f'id="{element_id}"', content)

    def test_energy_html_uses_shared_dark_theme(self) -> None:
        content = (ROOT / "web" / "energy.html").read_text(encoding="utf-8")
        self.assertIn("/static/tech.css", content)
        self.assertIn('data-fx="on"', content)
        self.assertIn('id="fx-toggle"', content)


if __name__ == "__main__":
    unittest.main()
