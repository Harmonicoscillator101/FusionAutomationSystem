"""HTTP integration checks; no live server or external connection is needed.

Run from the repository root:
    python -m unittest discover -s tests -p test_web_routes.py -v
"""

from html.parser import HTMLParser
import unittest

from fastapi.testclient import TestClient

from backend.main import app


class PageElements(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.ids = set()
        self.links = set()
        self.assets = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id"):
            self.ids.add(attrs["id"])
        if tag == "a" and attrs.get("href"):
            self.links.add(attrs["href"])
        if tag == "script" and attrs.get("src"):
            self.assets.append((attrs["src"], "script"))
        if tag == "link" and "stylesheet" in attrs.get("rel", "").split():
            self.assets.append((attrs["href"], "style"))


class WebRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        cls.client.close()

    def test_home_and_mission_share_the_v2_console_template(self):
        home = self.client.get("/")
        mission = self.client.get("/mission")
        self.assertEqual(home.status_code, 200)
        self.assertEqual(mission.status_code, 200)
        self.assertEqual(home.content, mission.content)
        self.assertTrue(home.headers["content-type"].startswith("text/html"))
        self.assertIn("V2", home.text)
        elements = PageElements(home.text)
        self.assertTrue(
            {
                "view-home", "view-mission", "view-monitor", "view-replay",
                "station-count", "telemetry-json", "hierarchy",
            }.issubset(elements.ids),
            "The served page must contain the V2 console and independent telemetry UI.",
        )

    def test_console_assets_are_served_with_browser_mime_types(self):
        elements = PageElements(self.client.get("/").text)
        urls = {url for url, _kind in elements.assets}
        self.assertTrue({
            "/static/mission/styles.css", "/static/mission/engine.js",
            "/static/mission/app.js",
        }.issubset(urls))
        for url, kind in elements.assets:
            with self.subTest(asset=url):
                self.assertTrue(url.startswith("/static/"))
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.content)
                mime = response.headers["content-type"].split(";", 1)[0]
                expected = {"text/css"} if kind == "style" else {
                    "text/javascript", "application/javascript",
                }
                self.assertIn(mime, expected)

    def test_health_contract_is_unchanged(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_module_directory_preserves_all_five_team_links(self):
        response = self.client.get("/modules")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("text/html"))
        elements = PageElements(response.text)
        self.assertTrue({
            "/network", "/mission", "/digital-twin", "/energy", "/governance",
        }.issubset(elements.links))

    def test_unimplemented_modules_keep_the_html_404(self):
        for route in ("/network", "/digital-twin", "/energy", "/governance"):
            with self.subTest(route=route):
                response = self.client.get(route)
                self.assertEqual(response.status_code, 404)
                self.assertTrue(response.headers["content-type"].startswith("text/html"))
                self.assertIn("/", PageElements(response.text).links)

    def test_missing_pages_and_static_files_keep_the_html_404(self):
        for route in ("/not-an-existing-module", "/static/not-an-existing-file.js"):
            with self.subTest(route=route):
                response = self.client.get(route)
                self.assertEqual(response.status_code, 404)
                self.assertTrue(response.headers["content-type"].startswith("text/html"))

    def test_project_files_are_not_public_routes(self):
        for route in ("/.env", "/backend/main.py", "/requirements.txt", "/.git/config"):
            with self.subTest(route=route):
                response = self.client.get(route)
                self.assertEqual(response.status_code, 404)
                self.assertTrue(response.headers["content-type"].startswith("text/html"))

    def test_static_mount_does_not_allow_encoded_parent_paths(self):
        for route in (
            "/static/%2e%2e/%2e%2e/backend/main.py",
            "/static/%2e%2e/%2e%2e/.env",
        ):
            with self.subTest(route=route):
                response = self.client.get(route)
                self.assertIn(response.status_code, (403, 404))


if __name__ == "__main__":
    unittest.main()
