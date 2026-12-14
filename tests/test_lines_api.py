import unittest

from backend.energy import grid, runtime
from backend.energy.routes import network_lines
from backend.main import app

REALISTIC_GROSS = {
    "tokamak-01": 0.802,
    "tokamak-02": 0.039,
    "stellarator-01": 5.619,
    "frc-01": 0.114,
}


class LinesApiTest(unittest.TestCase):
    """直接调用路由函数，避免依赖 TestClient 所需的 httpx。"""

    def setUp(self) -> None:
        runtime._reset_for_tests()

    def _warm(self, ticks: int = 40) -> None:
        for index in range(ticks):
            runtime.step(index * runtime.TICK_SECONDS, REALISTIC_GROSS)

    def test_lines_route_registered(self) -> None:
        routes = {}
        for route in app.routes:
            included_router = getattr(route, "original_router", None)
            nested_routes = getattr(included_router, "routes", None)
            if nested_routes is None:
                nested_routes = getattr(route, "routes", (route,))
            for nested_route in nested_routes:
                if hasattr(nested_route, "path"):
                    routes[nested_route.path] = nested_route
        self.assertIn("/api/network/lines", routes)
        self.assertIn("GET", routes["/api/network/lines"].methods)

    def test_lines_payload_before_first_tick(self) -> None:
        payload = network_lines()
        self.assertEqual(set(payload), {"tick_seconds", "solver", "pool", "nodes", "lines", "totals"})
        self.assertEqual(payload["nodes"], [])
        self.assertEqual(len(payload["lines"]), len(grid.LINES))
        self.assertEqual(payload["solver"]["loop_count"], 1)
        self.assertTrue(all(line["flow_mw"] == 0.0 for line in payload["lines"]))
        self.assertEqual(payload["totals"]["flow_mw"], 0.0)

    def test_lines_payload_shape(self) -> None:
        self._warm()
        payload = network_lines()
        self.assertEqual(len(payload["nodes"]), 10)
        self.assertEqual(len(payload["lines"]), len(grid.LINES))
        self.assertIn("injection_mw", payload["pool"])
        self.assertGreater(payload["totals"]["flow_mw"], 0.0)
        self.assertEqual(payload["solver"]["method"], "dc-gauss-seidel")
        self.assertTrue(payload["solver"]["converged"])
        self.assertLess(payload["solver"]["residual_mw"], 0.001)

    def test_every_node_has_coordinates(self) -> None:
        self._warm()
        payload = network_lines()
        self.assertTrue(0 <= payload["pool"]["x"] <= 1)
        self.assertTrue(0 <= payload["pool"]["y"] <= 1)
        self.assertEqual(len(payload["nodes"]), 10)
        for node in payload["nodes"]:
            self.assertTrue(0 <= node["x"] <= 1)
            self.assertTrue(0 <= node["y"] <= 1)

    def test_flows_conserve_at_nodes(self) -> None:
        self._warm()
        payload = network_lines()
        balance = {node["id"]: 0.0 for node in payload["nodes"]}
        balance[payload["pool"]["id"]] = 0.0
        for line in payload["lines"]:
            balance[line["a"]] -= line["flow_mw"]
            balance[line["b"]] += line["flow_mw"]
        for node in payload["nodes"]:
            injection = node["export_mw"] - node["import_mw"]
            self.assertAlmostEqual(balance[node["id"]], -injection, delta=0.01)
        self.assertAlmostEqual(balance[payload["pool"]["id"]], payload["pool"]["injection_mw"], delta=0.01)

    def test_dead_stations_import_power(self) -> None:
        self._warm()
        payload = network_lines()
        dead = [node for node in payload["nodes"] if node["id"] in {
            "station-05", "station-06", "station-07", "station-08", "station-09", "station-10"}]
        self.assertEqual(len(dead), 6)
        for node in dead:
            self.assertEqual(node["level"], 0)
            self.assertGreater(node["import_mw"], 0.0)


if __name__ == "__main__":
    unittest.main()
