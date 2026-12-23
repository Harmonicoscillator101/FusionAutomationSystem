"""Static integration checks for the AI Mission and home-page AI controls."""

from html.parser import HTMLParser
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class _Ids(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: list[str] = []

    def handle_starttag(self, tag, attrs) -> None:
        for name, value in attrs:
            if name == "id" and value:
                self.ids.append(value)


def _ids(relative: str) -> list[str]:
    parser = _Ids()
    parser.feed((ROOT / relative).read_text(encoding="utf-8"))
    return parser.ids


class AiMissionPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mission_html = (ROOT / "web" / "mission.html").read_text(encoding="utf-8")
        cls.mission_js = (ROOT / "web" / "static" / "mission" / "device-agents.js").read_text(encoding="utf-8")

    def test_ai_console_ids_exist_without_duplicates(self) -> None:
        ids = _ids("web/mission.html")
        self.assertEqual(len(ids), len(set(ids)), "mission.html 存在重复 id")
        required = {
            "ai-mode-label", "ai-console", "ai-mode-toggle", "run-ai-analysis", "toggle-takeover",
            "ai-result", "ai-result-reason", "ai-result-fallback", "ai-findings",
            "ai-tools", "ai-policy", "ai-history", "ai-history-body",
            "ai-takeover-hint", "ai-readonly-hint", "ai-console-error",
        }
        self.assertTrue(required <= set(ids), required - set(ids))

    def test_existing_mission_controls_are_preserved(self) -> None:
        ids = set(_ids("web/mission.html"))
        for element_id in (
            "monitored-device", "live-fault", "fault-severity", "replay-prev",
            "replay-next", "replay-play", "replay-range", "export-events",
            "live-events", "open-replay", "view-live", "view-replay", "view-guide",
        ):
            self.assertIn(element_id, ids)

    def test_ai_console_is_loaded_from_native_module(self) -> None:
        self.assertIn('/static/mission/device-agents.js', self.mission_html)
        self.assertNotIn("cdn.", self.mission_html)
        self.assertNotIn("http://", self.mission_html)
        self.assertNotIn("https://", self.mission_html)

    def test_ai_console_wires_all_endpoints_and_fallback_copy(self) -> None:
        for endpoint in (
            "/api/ai/status", "/api/ai/analyze", "/api/ai/runs?limit=5",
            "/api/ai/takeover", "/api/ai/mode",
        ):
            self.assertIn(endpoint, self.mission_js)
        self.assertIn("模型不可用，已使用确定性回退", self.mission_js)
        self.assertIn("启动真实 AI 模式", self.mission_js)
        self.assertIn("切回 Mock 模式", self.mission_js)
        self.assertIn("run-ai-analysis", self.mission_js)
        self.assertIn("toggle-takeover", self.mission_js)
        self.assertIn("ai-mode-toggle", self.mission_js)
        self.assertIn("ai-fallback-reason", self.mission_js)


class HomeAiModeTest(unittest.TestCase):
    def test_home_exposes_ai_mode_status(self) -> None:
        index_html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        demo_js = (ROOT / "web" / "static" / "demo.js").read_text(encoding="utf-8")
        self.assertIn('id="home-ai-mode"', index_html)
        self.assertIn("/api/ai/status", demo_js)
        self.assertIn('id="home-ai-select"', index_html)
        self.assertIn("/api/ai/mode", demo_js)
        self.assertNotIn('id="demo-trigger-fault"', index_html)
        self.assertIn('href="/network#demand-control"', index_html)

    def test_readme_documents_real_agent_and_endpoints(self) -> None:
        content = (ROOT / "README.md").read_text(encoding="utf-8")
        for text in (
            "DeepSeek 系统管理 Agent", "FAS_AI_MODE=live", "FAS_AI_API_KEY",
            "GET /api/ai/status", "POST /api/ai/analyze", "POST /api/ai/takeover",
            "POST /api/ai/mode", "启动真实 AI 模式",
            "模型不可用，已使用确定性回退",
        ):
            self.assertIn(text, content)


if __name__ == "__main__":
    unittest.main()
