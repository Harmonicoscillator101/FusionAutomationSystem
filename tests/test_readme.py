import re
import unittest
from pathlib import Path

from backend.demo import router as demo_router
from backend.device_agents import router as device_agents_router
from backend.digital_twin import router as digital_twin_router
from backend.ai.routes import router as ai_router
from backend.demo import CITY_NAME, VIRTUAL_GRID_POINT, router as demo_router


ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
ROUTERS = (demo_router, device_agents_router, digital_twin_router, ai_router)


def _route_matches(documented: str, actual: str) -> bool:
    documented_parts = documented.strip("/").split("/")
    actual_parts = actual.strip("/").split("/")
    if len(documented_parts) != len(actual_parts):
        return False
    return all(
        left == right
        or (left.startswith("{") and left.endswith("}"))
        or (right.startswith("{") and right.endswith("}"))
        for left, right in zip(documented_parts, actual_parts)
    )


class ReadmeConsistencyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.content = README.read_text(encoding="utf-8")

    def test_documented_api_paths_are_registered(self) -> None:
        active_content = self.content.split("### 旧能源接口", 1)[0]
        documented = re.findall(r"`(?:GET|POST|PATCH) (/api/[^` ]+)`", active_content)
        actual = [route.path for router in ROUTERS for route in router.routes]
        for path in documented:
            path = path.split("?", 1)[0]
            self.assertTrue(any(_route_matches(path, candidate) for candidate in actual), path)

    def test_named_files_exist(self) -> None:
        paths = (
            "backend/main.py",
            "backend/digital_twin.py",
            "backend/demo.py",
            "backend/ai/config.py",
            "backend/ai/providers.py",
            "backend/ai/tools.py",
            "backend/ai/policy.py",
            "backend/ai/orchestrator.py",
            "backend/ai/routes.py",
            "backend/energy/sites.py",
            "backend/energy/balance.py",
            "backend/energy/grid.py",
            "backend/energy/events.py",
            "backend/energy/runtime.py",
            "backend/energy/routes.py",
            "scripts/start-fas.ps1",
            "scripts/start-fas.bat",
            "scripts/start-fas.sh",
            ".env.example",
            "web/energy.html",
            "web/network.html",
            "web/static/geo/china.js",
            "web/static/tech.css",
            "web/static/module-nav.css",
        )
        for relative in paths:
            self.assertTrue((ROOT / relative).exists(), relative)

    def test_completion_and_limit_wording(self) -> None:
        self.assertIn("单城市", self.content)
        self.assertIn("虚拟并网点", self.content)
        self.assertIn("GET /api/demo/supply", self.content)
        self.assertIn("暂未挂载", self.content)
        self.assertIn(CITY_NAME, self.content)
        self.assertIn(VIRTUAL_GRID_POINT, self.content)


if __name__ == "__main__":
    unittest.main()
