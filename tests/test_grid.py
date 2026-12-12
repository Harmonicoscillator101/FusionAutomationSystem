import unittest

from backend.energy import grid
from backend.energy.sites import STATIONS


class GridTest(unittest.TestCase):
    def test_topology_is_tree(self) -> None:
        nodes = set(grid.GEO)
        self.assertEqual(len(nodes), 11)
        self.assertEqual(len(grid.LINES), 10)
        self.assertEqual(len({tuple(sorted((line.a, line.b))) for line in grid.LINES}), 10)
        seen = {grid.POOL_ID}
        changed = True
        while changed:
            changed = False
            for line in grid.LINES:
                if line.a in seen or line.b in seen:
                    before = len(seen)
                    seen.update((line.a, line.b))
                    changed |= len(seen) > before
        self.assertEqual(seen, nodes)

    def test_geo_covers_all_nodes(self) -> None:
        self.assertEqual(set(grid.GEO), {grid.POOL_ID, *(station.id for station in STATIONS)})
        self.assertTrue(all(0 <= value <= 1 for point in grid.GEO.values() for value in point))

    def test_zero_injection_gives_zero_flow(self) -> None:
        result = grid.settle({station.id: 0.0 for station in STATIONS})
        self.assertTrue(all(line["magnitude_mw"] == 0.0 and line["loading"] == 0.0 for line in result["lines"]))

    def test_flow_conservation(self) -> None:
        injections = {station.id: value for station, value in zip(STATIONS, (0.3, -0.2, 0.4, -0.1, 0.2, -0.1, 0.1, -0.15, 0.05, -0.1))}
        result = grid.settle(injections, pool_support_mw=10.0)
        balance = {station.id: 0.0 for station in STATIONS} | {grid.POOL_ID: 0.0}
        for line in result["lines"]:
            flow = line["flow_mw"]
            balance[line["a"]] -= flow
            balance[line["b"]] += flow
        for station_id, injection in injections.items():
            self.assertAlmostEqual(balance[station_id], -injection, delta=1e-9)
        self.assertAlmostEqual(balance[grid.POOL_ID], result["pool"]["injection_mw"], delta=1e-9)

    def test_direction_follows_surplus(self) -> None:
        result = grid.settle({"station-03": 1.0}, pool_support_mw=10.0)
        line = next(line for line in result["lines"] if {line["a"], line["b"]} == {"station-03", "station-04"})
        self.assertEqual((line["from"], line["to"]), ("station-03", "station-04"))
        self.assertAlmostEqual(line["magnitude_mw"], 1.0)

    def test_curtailment_when_surplus_exceeds_pool(self) -> None:
        result = grid.settle({"station-01": 1.0, "station-03": 1.0}, 0.6)
        self.assertAlmostEqual(result["curtailed_mw"], 1.4)
        self.assertAlmostEqual(result["pool"]["injection_mw"], 0.6)
        self.assertAlmostEqual(result["stations"]["station-01"]["injection_mw"], 0.3)

    def test_unmet_when_deficit_exceeds_pool(self) -> None:
        result = grid.settle({"station-01": -1.0, "station-03": -1.0}, 0.6)
        self.assertAlmostEqual(result["unmet_total_mw"], 1.4)
        self.assertAlmostEqual(result["pool"]["injection_mw"], -0.6)
        self.assertAlmostEqual(sum(item["unmet_mw"] for item in result["stations"].values()), 1.4)

    def test_overloaded_flag(self) -> None:
        result = grid.settle({"station-03": 10.0}, pool_support_mw=10.0)
        line = next(line for line in result["lines"] if line["a"] == "station-04" and line["b"] == "station-03")
        self.assertTrue(line["overloaded"])
        self.assertGreater(line["loading"], 1.0)

    def test_reference_case(self) -> None:
        net = {"station-01": 0.754, "station-02": 0.035, "station-03": 5.113, "station-04": 0.099}
        demand = {station.id: station.city_load_mw for station in STATIONS}
        result = grid.settle(grid.injections_from(net, demand))
        self.assertAlmostEqual(result["curtailed_mw"], 0.20, delta=0.02)
        self.assertAlmostEqual(result["pool"]["injection_mw"], 0.60, delta=0.02)
        line = next(line for line in result["lines"] if line["a"] == "station-04" and line["b"] == "station-03")
        self.assertAlmostEqual(line["magnitude_mw"], 1.34, delta=0.02)
        self.assertAlmostEqual(line["loading"], 0.54, delta=0.02)
        highest = max(result["lines"], key=lambda item: item["loading"])
        self.assertEqual((highest["a"], highest["b"]), ("station-01", "station-07"))


if __name__ == "__main__":
    unittest.main()
