"""Cross-module navigation must be present on every FAS module page."""

from __future__ import annotations

from html.parser import HTMLParser
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODULE_LINKS = ["/", "/digital-twin", "/mission", "/network"]
PAGES = [
    ("web/index.html", "/"),
    ("web/digital-twin.html", "/digital-twin"),
    ("web/mission.html", "/mission"),
    ("web/energy.html", "/network"),
    ("web/network.html", "/network"),
]


class _ModuleNavParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.navs: list[dict] = []
        self._active: dict | None = None
        self._depth = 0
        self._capture_label = False
        self._label_parts: list[str] = []

    def handle_starttag(self, tag, attrs) -> None:
        attributes = dict(attrs)
        if tag == "nav" and "module-nav" in attributes.get("class", "").split():
            self._active = {"hrefs": [], "current": [], "label": ""}
            self._depth = 1
            return
        if self._active is None:
            return
        self._depth += 1
        if tag == "a":
            self._active["hrefs"].append(attributes.get("href", ""))
            if attributes.get("aria-current") == "page":
                self._active["current"].append(attributes.get("href", ""))
        if tag == "span" and "module-nav-label" in attributes.get("class", "").split():
            self._capture_label = True
            self._label_parts = []

    def handle_data(self, data) -> None:
        if self._capture_label:
            self._label_parts.append(data)

    def handle_endtag(self, tag) -> None:
        if self._active is None:
            return
        if tag == "span" and self._capture_label:
            self._active["label"] = "".join(self._label_parts).strip()
            self._capture_label = False
        self._depth -= 1
        if self._depth == 0:
            self.navs.append(self._active)
            self._active = None


def _parse(relative: str) -> tuple[str, list[dict]]:
    content = (ROOT / relative).read_text(encoding="utf-8")
    parser = _ModuleNavParser()
    parser.feed(content)
    return content, parser.navs


class ModuleNavigationTest(unittest.TestCase):
    def test_every_module_page_has_shared_module_nav(self) -> None:
        for relative, current in PAGES:
            with self.subTest(page=relative):
                content, navs = _parse(relative)
                self.assertIn("/static/module-nav.css", content)
                self.assertEqual(len(navs), 1, f"{relative} 应只有一个模块导航")
                nav = navs[0]
                self.assertEqual(nav["label"], "模块导航")
                self.assertEqual(nav["hrefs"], MODULE_LINKS)
                self.assertEqual(nav["current"], [current], f"{relative} 当前模块高亮错误")

    def test_energy_and_network_share_the_same_navigation(self) -> None:
        energy = (ROOT / "web" / "energy.html").read_bytes()
        network = (ROOT / "web" / "network.html").read_bytes()
        self.assertEqual(energy, network)

    def test_module_nav_is_in_site_header(self) -> None:
        for relative, _ in PAGES:
            with self.subTest(page=relative):
                content = (ROOT / relative).read_text(encoding="utf-8")
                header = content.split('<header class="site-header">', 1)[1].split("</header>", 1)[0]
                self.assertIn('<nav class="module-nav"', header)


if __name__ == "__main__":
    unittest.main()
