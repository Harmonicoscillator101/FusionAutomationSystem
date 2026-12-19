import asyncio
import unittest
from pathlib import Path

from starlette.requests import Request
from starlette.responses import Response

from backend.main import app, no_cache_pages, should_no_cache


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
        for asset in ("/static/tech.css", "/static/supply/page.css", "/static/supply/page.js"):
            self.assertIn(asset, content)

    def test_energy_html_has_required_ids(self) -> None:
        content = (ROOT / "web" / "energy.html").read_text(encoding="utf-8")
        for element_id in (
            "supply-total", "city-demand-metric", "supply-gap", "supply-risk",
            "supply-diagram", "supply-devices", "vpp-supply", "city-demand",
        ):
            self.assertIn(f'id="{element_id}"', content)

    def test_energy_html_uses_shared_dark_theme(self) -> None:
        content = (ROOT / "web" / "energy.html").read_text(encoding="utf-8")
        self.assertIn("/static/tech.css", content)
        self.assertIn('data-fx="on"', content)
        self.assertIn("虚拟并网点", content)
        self.assertIn("城市负荷", content)

    def test_page_routes_get_no_store_headers(self) -> None:
        """N7：无 .html 后缀的页面路由也必须带禁缓存头。"""
        async def call_next(_request):
            return Response("ok")

        for path in ("/", "/energy", "/network", "/mission", "/digital-twin", "/digital-twin/tokamak-01", "/static/energy/page.js"):
            self.assertTrue(should_no_cache(path), path)
            scope = {
                "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                "method": "GET", "scheme": "http", "path": path, "raw_path": path.encode(),
                "query_string": b"", "headers": [], "client": ("127.0.0.1", 1), "server": ("test", 80),
            }
            response = asyncio.run(no_cache_pages(Request(scope), call_next))
            self.assertIn("no-store", response.headers.get("cache-control", ""), path)
            self.assertEqual(response.headers.get("pragma"), "no-cache", path)
            self.assertEqual(response.headers.get("expires"), "0", path)


if __name__ == "__main__":
    unittest.main()
