"""电站之间的网架与迭代直流潮流计算。

与旧版的差别：不再用"子树求和"直接推支路潮流，而是把支路写成电纳、以
上级电网为平衡节点，用 Gauss-Seidel 逐次迭代解 ``B'θ = P``，收敛后由
``f = (θi − θj) / x`` 得支路潮流。树状网架上两者结果相同（只有一条通路），
因此真正让迭代有意义的是新增的 武汉—兰州 联络线：它把网架变成**单环**
拓扑，潮流会按阻抗分配，而不是按子树分配。

口径说明（可直接讲）：直流近似，只算有功、不计网损；支路电抗为相对值
（pu），因此潮流分配比例正确，绝对电压与无功不在本模型范围内。
"""

from __future__ import annotations

from dataclasses import dataclass

from .sites import STATIONS


POOL_ID = "pool"
POOL_SUPPORT_MW = 0.60

DC_TOLERANCE_MW_X = 1e-6
DC_MAX_ITERATIONS = 400


@dataclass(frozen=True)
class Line:
    a: str
    b: str
    capacity_mw: float
    x_pu: float = 0.05


LINES: tuple[Line, ...] = (
    Line("pool", "station-04", 2.0, 0.02),
    Line("station-04", "station-09", 0.6, 0.05),
    Line("station-09", "station-06", 0.4, 0.05),
    Line("station-04", "station-03", 2.5, 0.03),
    Line("station-04", "station-08", 1.2, 0.04),
    Line("station-08", "station-05", 0.6, 0.05),
    Line("station-08", "station-02", 1.4, 0.05),
    Line("station-02", "station-01", 1.4, 0.04),
    Line("station-01", "station-07", 0.6, 0.06),
    Line("station-07", "station-10", 0.4, 0.06),
    Line("station-08", "station-09", 0.8, 0.10),   # 武汉—兰州联络线：使网架成环，迭代才有意义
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
    if len(edges) != len(LINES):
        raise ValueError("duplicate line in topology")
    if any(line.x_pu <= 0 for line in LINES):
        raise ValueError("line reactance must be positive")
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


def loop_count() -> int:
    """返回独立回路数（支路数 − 节点数 + 1），用于文档与测试。"""

    return len({tuple(sorted((line.a, line.b))) for line in LINES}) - len(GEO) + 1


def solve_dc(injections: dict[str, float]) -> dict:
    """Gauss-Seidel 迭代求直流潮流。

    固定 ``θ_pool = 0``（平衡节点），其余节点按 ``θi = (Pi + Σ Bij θj) / Σ Bij``
    逐次更新，直到最大修正量小于阈值。平衡节点承担的注入由各站注入之和反推。
    """

    nodes = _validate_topology()
    station_ids = [station.id for station in STATIONS]
    adjacency: dict[str, list[tuple[str, float]]] = {node: [] for node in nodes}
    for line in LINES:
        b = 1.0 / line.x_pu
        adjacency[line.a].append((line.b, b))
        adjacency[line.b].append((line.a, b))

    theta = {node: 0.0 for node in nodes}
    max_change = 0.0
    iterations = 0
    for iterations in range(1, DC_MAX_ITERATIONS + 1):
        max_change = 0.0
        for node in station_ids:
            neighbours = adjacency[node]
            denom = sum(b for _, b in neighbours)
            if denom <= 0:
                continue
            total = injections.get(node, 0.0)
            for other, b in neighbours:
                total += b * theta[other]
            updated = total / denom
            max_change = max(max_change, abs(updated - theta[node]))
            theta[node] = updated
        if max_change < DC_TOLERANCE_MW_X:
            break

    flows = [(theta[line.a] - theta[line.b]) / line.x_pu for line in LINES]
    residual = {node: injections.get(node, 0.0) for node in station_ids}
    for flow, line in zip(flows, LINES):
        if line.a in residual:
            residual[line.a] -= flow
        if line.b in residual:
            residual[line.b] += flow
    return {
        "theta": theta,
        "flows": flows,
        "iterations": iterations,
        "converged": iterations < DC_MAX_ITERATIONS,
        "residual_mw": max((abs(value) for value in residual.values()), default=0.0),
        "slack_injection": -sum(injections.values()),
        "max_change": max_change,
    }


def settle(injections: dict[str, float], pool_support_mw: float = POOL_SUPPORT_MW) -> dict:
    """按上级电网能力与迭代直流潮流解算潮流、弃电与缺电。"""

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

    solution = solve_dc(adjusted)
    lines = []
    for index, line in enumerate(LINES):
        flow = solution["flows"][index]
        magnitude = abs(flow)
        lines.append({
            "a": line.a, "b": line.b, "capacity_mw": line.capacity_mw, "x_pu": line.x_pu,
            "flow_mw": round(flow, 3), "magnitude_mw": round(magnitude, 3),
            "from": line.a if flow > 0 else line.b, "to": line.b if flow > 0 else line.a,
            "loading": round(magnitude / line.capacity_mw, 3),
            "overloaded": magnitude / line.capacity_mw > 1.0,
        })
    return {
        "method": "dc-gauss-seidel",
        "iterations": solution["iterations"],
        "converged": solution["converged"],
        "residual_mw": round(solution["residual_mw"], 6),
        "loop_count": loop_count(),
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