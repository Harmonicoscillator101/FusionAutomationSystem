"""README 与代码的一致性检查。

只做一件事：README 里出现的每个接口、每个被点名的模块文件，都必须在仓库里真实存在。
防止文档写得漂亮、代码里查不到。
"""

import re
import unittest
from pathlib import Path

from backend import demo, device_agents, digital_twin
from backend.energy import routes as energy_routes

ROOT = Path(__file__).resolve().parents[1]


def normalize(path: str) -> str:
    """把 {device_id} 与 {id} 这类路径参数统一成 {}，只比较骨架。"""

    return re.sub(r"\{[^}]+\}", "{}", path).split("?")[0]


def registered_api_paths() -> set[str]:
    """直接遍历各 APIRouter，避免依赖 FastAPI 版本内部的 app.routes 结构。"""

    paths: set[str] = set()
    for router in (digital_twin.router, demo.router, device_agents.router, energy_routes.router):
        for route in router.routes:
            # 该版本 FastAPI 的 route.path 已包含 router 前缀。
            path = getattr(route, "path", "")
            if path:
                paths.add(normalize(path))
    return paths


def _segments(path: str) -> list[str]:
    return [part for part in path.strip("/").split("/") if part]


def matches_registered(doc_path: str, routes: set[str]) -> bool:
    """逐段比对；路由里的 {} 可以吞掉任意一段（如 /pulse/{action} 对应 /pulse/start）。"""

    doc = _segments(doc_path)
    for route in routes:
        seg = _segments(route)
        if len(seg) == len(doc) and all(
            want == have or have == "{}" for want, have in zip(doc, seg)
        ):
            return True
    return False


class ReadmeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = (ROOT / "README.md").read_text(encoding="utf-8")

    def test_every_readme_endpoint_exists(self) -> None:
        routes = registered_api_paths()
        self.assertTrue(routes, "应用没有注册任何 /api 路由")
        tokens = set(re.findall(r"`(GET|POST|PATCH|PUT|DELETE)\s+(/[^`]+)`", self.text))
        self.assertTrue(tokens, "README 里没有识别到任何接口条目")
        for method, path in tokens:
            if not path.startswith("/api"):
                continue  # 正文里可能有 PATCH /inputs 这类缩写，只校验完整路径
            self.assertTrue(
                matches_registered(normalize(path), routes),
                f"README 写了不存在的接口：{method} {path}",
            )

    def test_every_readme_module_exists(self) -> None:
        for rel in (
            "backend/energy/sites.py",
            "backend/energy/balance.py",
            "backend/energy/grid.py",
            "backend/energy/events.py",
            "backend/energy/runtime.py",
            "backend/energy/routes.py",
            "web/energy.html",
            "web/network.html",
            "web/static/tech.css",
            "web/static/geo/china.js",
            "web/static/energy/page.js",
            "web/static/network/page.js",
        ):
            self.assertTrue((ROOT / rel).exists(), f"README 点名的文件不存在：{rel}")

    def test_readme_documents_thresholds_from_code(self) -> None:
        from backend.energy import balance

        for name in (
            "LEVEL1_SHORTFALL_RATIO",
            "LEVEL2_SHORTFALL_RATIO",
            "LEVEL2_SOC_FLOOR",
            "LEVEL1_DWELL_SECONDS",
            "LEVEL2_DWELL_SECONDS",
        ):
            self.assertIn(name, self.text, f"README 没有写出阈值常量 {name}")
            self.assertIn(str(getattr(balance, name)), self.text, f"README 中 {name} 的数值与代码不一致")

    def test_readme_marks_energy_pages_as_delivered(self) -> None:
        self.assertNotIn("**能源模块**（`/network`、`/energy`）接入", self.text)
        self.assertIn("已完成", self.text)


if __name__ == "__main__":
    unittest.main()
