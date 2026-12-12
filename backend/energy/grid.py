"""电站之间的树形网架与无阻塞潮流纯计算模块。"""

from __future__ import annotations

from dataclasses import dataclass

from .sites import STATIONS


POOL_ID = "pool"
POOL_SUPPORT_MW = 0.60


@dataclass(frozen=True)
class Line:
    a: str
    b: str
    capacity_mw: float


LINES: tuple[Line, ...] = (
    Line("pool", "station-04", 2.0),
    Line("station-04", "station-09", 0.6),
    Line("station-09", "station-06", 0.4),
    Line("station-04", "station-03", 2.5),
    Line("station-04", "station-08", 1.2),
    Line("station-08", "station-05", 0.6),
    Line("station-08", "station-02", 0.8),
    Line("station-02", "station-01", 0.6),
    Line("station-01", "station-07", 0.6),
    Line("station-07", "station-10", 0.4),
)


GEO: dict[str, tuple[float, float]] = {
    "pool": (0.08, 0.12), "station-06": (0.454, 0.138), "station-09": (0.223, 0.329),
    "station-10": (0.862, 0.329), "station-04": (0.419, 0.404), "station-02": (0.742, 0.504),
    "station-07": (0.904, 0.533), "station-08": (0.627, 0.558), "station-03": (0.235, 0.554),
    "station-01": (0.904, 0.588), "station-05": (0.619, 0.896),
}


def injections_from(net_mw: dict[str, float], demand_mw: dict[str, float]) -> dict[str, float]:
    """计算网架中各站的净注入，不包含 pool。"""

    return {station.id: net_mw.get(station.id, 0.0) - demand_mw.get(station.id, 0.0) for station in STATIONS}


def _validate_topology() -> set[str]:
    nodes = set(GEO)
    edges = {(min(line.a, line.b), max(line.a, line.b)) for line in LINES}
    if any(line.a not in nodes or line.b not in nodes for line in LINES):
        raise ValueError("LINES contains a node missing from GEO")
    if len(LINES) != len(nodes) - 1 or len(edges) != len(LINES):
        raise ValueError("grid topology must be a tree")
    adjacency = {node: [] for node in nodes}
    for line in LINES:
        adjacency[line.a].append(line.b)
        adjacency[line.b].append(line.a)
    visited: set[str] = set()
    stack = [POOL_ID]
    while stack:
        node = stack.pop()
        if node in visited:
            continue
        visited.add(node)
        stack.extend(neighbor for neighbor in adjacency[node] if neighbor not in visited)
    if visited != nodes:
        raise ValueError("grid topology is not connected to pool")
    return nodes


def settle(injections: dict[str, float], pool_support_mw: float = POOL_SUPPORT_MW) -> dict:
    """按上级电网能力和树形线路解算潮流、弃电与缺电。"""

    nodes = _validate_topology()
    station_ids = nodes - {POOL_ID}
    original = {station_id: injections.get(station_id, 0.0) for station_id in station_ids}
    surplus = sum(value for value in original.values() if value > 0)
    deficit = -sum(value for value in original.values() if value < 0)
    net = surplus - deficit
    curtailed = 0.0
    unmet_total = 0.0
    adjusted = dict(original)
    if net > pool_support_mw:
        curtailed = net - pool_support_mw
        factor = 1.0 - curtailed / surplus if surplus else 1.0
        adjusted = {key: value * factor if value > 0 else value for key, value in original.items()}
        pool_injection = pool_support_mw
    elif net < -pool_support_mw:
        unmet_total = -pool_support_mw - net
        factor = 1.0 - unmet_total / deficit if deficit else 1.0
        adjusted = {key: value * factor if value < 0 else value for key, value in original.items()}
        pool_injection = -pool_support_mw
    else:
        pool_injection = net

    adjacency = {node: [] for node in nodes}
    for index, line in enumerate(LINES):
        adjacency[line.a].append((line.b, index))
        adjacency[line.b].append((line.a, index))
    parent: dict[str, str | None] = {POOL_ID: None}
    parent_edge: dict[str, int] = {}
    order = [POOL_ID]
    for node in order:
        for child, edge_index in adjacency[node]:
            if child not in parent:
                parent[child] = node
                parent_edge[child] = edge_index
                order.append(child)
    subtree = {node: adjusted.get(node, 0.0) for node in station_ids}
    subtree[POOL_ID] = 0.0
    for node in reversed(order[1:]):
        subtree[parent[node]] += subtree[node]
    lines = []
    for index, line in enumerate(LINES):
        child = line.b if parent.get(line.b) == line.a else line.a
        subtree_sum = subtree[child]
        flow = -subtree_sum if child == line.b else subtree_sum
        magnitude = abs(flow)
        lines.append({
            "a": line.a, "b": line.b, "capacity_mw": line.capacity_mw,
            "flow_mw": round(flow, 3), "magnitude_mw": round(magnitude, 3),
            "from": line.a if flow > 0 else line.b, "to": line.b if flow > 0 else line.a,
            "loading": round(magnitude / line.capacity_mw, 3),
            "overloaded": magnitude / line.capacity_mw > 1.0,
        })
    return {
        "pool": {"id": POOL_ID, "support_mw": pool_support_mw, "injection_mw": round(pool_injection, 3)},
        "curtailed_mw": round(curtailed, 3), "unmet_total_mw": round(unmet_total, 3),
        "lines": lines,
        "stations": {
            station_id: {
                "injection_mw": round(adjusted[station_id], 3),
                "export_mw": round(max(0.0, adjusted[station_id]), 3),
                "import_mw": round(max(0.0, -adjusted[station_id]), 3),
                "unmet_mw": round(max(0.0, -original[station_id]) - max(0.0, -adjusted[station_id]), 3),
            } for station_id in station_ids
        },
    }
