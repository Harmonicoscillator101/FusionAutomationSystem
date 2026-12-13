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

    def test_network_html_uses_shared_dark_theme(self) -> None:
        content = (ROOT / "web" / "network.html").read_text(encoding="utf-8")
        self.assertIn("/static/tech.css", content)

    def test_china_outline_asset_is_bundled(self) -> None:
        geo = ROOT / "web" / "static" / "geo" / "china.js"
        self.assertTrue(geo.exists())
        text = geo.read_text(encoding="utf-8")
        self.assertIn("export const CHINA", text)
        self.assertGreater(len(text), 30000, "省级边界点太少，可能被误删")

    def test_network_page_imports_china_outline(self) -> None:
        script = (ROOT / "web" / "static" / "network" / "page.js").read_text(encoding="utf-8")
        self.assertIn('from "/static/geo/china.js"', script)
        self.assertIn("treePositions", script)
        self.assertIn("applyFx", script)


if __name__ == "__main__":
    unittest.main()
