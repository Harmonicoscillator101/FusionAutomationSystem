import re
import unittest
from pathlib import Path

from backend.demo import router as demo_router
from backend.device_agents import router as device_agents_router
from backend.digital_twin import router as digital_twin_router
from backend.energy.routes import router as energy_router
from backend.energy.balance import (
    LEVEL1_DWELL_SECONDS,
    LEVEL1_SHORTFALL_RATIO,
    LEVEL2_DWELL_SECONDS,
    LEVEL2_SHORTFALL_RATIO,
    LEVEL2_SOC_FLOOR,
)
from backend.energy.grid import POOL_SUPPORT_MW


ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
ROUTERS = (demo_router, device_agents_router, digital_twin_router, energy_router)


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
        documented = re.findall(r"`(?:GET|POST|PATCH) (/api/[^` ]+)`", self.content)
        actual = [route.path for router in ROUTERS for route in router.routes]
        for path in documented:
            path = path.split("?", 1)[0]
            self.assertTrue(any(_route_matches(path, candidate) for candidate in actual), path)

    def test_named_files_exist(self) -> None:
        paths = (
            "backend/main.py",
            "backend/digital_twin.py",
            "backend/demo.py",
            "backend/energy/sites.py",
            "backend/energy/balance.py",
            "backend/energy/grid.py",
            "backend/energy/events.py",
            "backend/energy/runtime.py",
            "backend/energy/routes.py",
            "web/energy.html",
            "web/network.html",
            "web/static/geo/china.js",
            "web/static/tech.css",
        )
        for relative in paths:
            self.assertTrue((ROOT / relative).exists(), relative)

    def test_threshold_names_and_values_match_source(self) -> None:
        constants = {
            "LEVEL1_SHORTFALL_RATIO": LEVEL1_SHORTFALL_RATIO,
            "LEVEL2_SHORTFALL_RATIO": LEVEL2_SHORTFALL_RATIO,
            "LEVEL2_SOC_FLOOR": LEVEL2_SOC_FLOOR,
            "LEVEL1_DWELL_SECONDS": LEVEL1_DWELL_SECONDS,
            "LEVEL2_DWELL_SECONDS": LEVEL2_DWELL_SECONDS,
            "POOL_SUPPORT_MW": POOL_SUPPORT_MW,
        }
        for name, value in constants.items():
            self.assertIn(name, self.content)
            match = re.search(rf"`{name}`[^\n]*\|\s*([0-9.]+)\s*\|", self.content)
            self.assertIsNotNone(match, name)
            self.assertAlmostEqual(float(match.group(1)), value, msg=name)

    def test_completion_and_limit_wording(self) -> None:
        self.assertIn("/network`、`/energy`）已完成", self.content)
        self.assertIn("刻意没有 `/api/plan/apply`", self.content)
        self.assertNotIn("能源模块接入…", self.content)
        self.assertIn("180 个采样槽", self.content)
        self.assertIn("不保证严格先后", self.content)
        self.assertIn("迭代直流潮流", self.content)
        self.assertIn("摆动方程", self.content)


if __name__ == "__main__":
    unittest.main()
