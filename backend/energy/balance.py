"""能源平衡纯计算模块。

本模块只负责给定电力供需与储能状态后算出该做什么，不负责记录历史、
发通知或修改装置状态。时间由调用方以秒传入，所有函数均不读取全局状态。
"""

from __future__ import annotations

import math


LEVEL1_SHORTFALL_RATIO = 0.05
LEVEL2_SHORTFALL_RATIO = 0.15
LEVEL2_SOC_FLOOR = 0.15
LEVEL1_DWELL_SECONDS = 3.0
LEVEL2_DWELL_SECONDS = 1.0


def _positive_zero(value: float) -> float:
    """把可能由浮点运算产生的负零归一成正零。"""

    return value + 0.0


def city_load_mw(base_load_mw: float, elapsed_seconds: float) -> float:
    """按日周期和六小时峰谷变化计算城市负荷。"""

    daily = base_load_mw * (1 + 0.06 * math.sin(2 * math.pi * elapsed_seconds / 86400))
    square_sign = 1 if math.floor(elapsed_seconds / 21600) % 2 else -1
    load = daily + square_sign * base_load_mw * 0.04
    return _positive_zero(round(max(load, base_load_mw * 0.85), 3))


def dispatch_storage(
    soc: float,
    capacity_mwh: float,
    power_mw: float,
    need_mw: float,
    dt_seconds: float,
) -> dict:
    """按功率、剩余能量和缺口三重约束计算储能放电。

    ``dt_seconds`` 以秒传入，内部换算成小时后与 MWh 容量相乘；此前直接把
    秒当小时用，导致满电到空只要几拍，是必须修的单位错误。
    """

    if need_mw <= 0 or capacity_mwh <= 0:
        return {
            "delivered_mw": 0.0,
            "new_soc": soc,
            "energy_used_mwh": 0.0,
            "exhausted": soc <= 0.0,
        }

    safe_dt = max(dt_seconds, 0.001)
    dt_hours = safe_dt / 3600.0
    available_energy_mwh = max(0.0, soc) * capacity_mwh
    energy_power_limit = available_energy_mwh / dt_hours if dt_hours > 0 else 0.0
    delivered_mw = round(max(0.0, min(power_mw, energy_power_limit, need_mw)), 3)
    energy_used_mwh = round(delivered_mw * dt_hours, 6)
    new_soc = max(0.0, min(1.0, soc - energy_used_mwh / capacity_mwh))
    new_soc = _positive_zero(round(new_soc, 4))
    return {
        "delivered_mw": _positive_zero(delivered_mw),
        "new_soc": new_soc,
        "energy_used_mwh": _positive_zero(energy_used_mwh),
        "exhausted": new_soc <= 0.0,
    }


def dispatch_metrics(
    net_mw: float,
    demand_mw: float,
    soc: float,
    capacity_mwh: float,
    power_mw: float,
    dt_seconds: float,
) -> dict:
    """计算电站净功率、负荷、储能放电和放电后的缺口指标。"""

    gap = max(0.0, demand_mw - net_mw)
    dispatch = dispatch_storage(soc, capacity_mwh, power_mw, gap, dt_seconds)
    shortfall = max(0.0, round(gap - dispatch["delivered_mw"], 3))
    shortfall = _positive_zero(shortfall)
    reserve_ratio = soc if capacity_mwh > 0 else 0.0
    return {
        "net_mw": _positive_zero(round(net_mw, 3)),
        "demand_mw": _positive_zero(round(demand_mw, 3)),
        "gap_mw": _positive_zero(round(gap, 3)),
        "shortfall_mw": shortfall,
        "soc": dispatch["new_soc"],
        "delivered_mw": dispatch["delivered_mw"],
        "reserve_ratio": _positive_zero(round(reserve_ratio, 3)),
        "exhausted": dispatch["exhausted"],
    }


def classify_level(shortfall_mw: float, demand_mw: float, soc: float, dwell_seconds: float) -> dict:
    """按缺口比例、储能下限和持续时间判定越限等级。"""

    if demand_mw <= 0:
        return {"level": 0, "reasons": [], "escalate": False}

    ratio = shortfall_mw / demand_mw
    level2_reasons: list[str] = []
    if ratio >= LEVEL2_SHORTFALL_RATIO and dwell_seconds >= LEVEL2_DWELL_SECONDS:
        level2_reasons.append(
            f"shortfall_ratio={ratio:.3f} >= {LEVEL2_SHORTFALL_RATIO:.2f}"
        )
    if (
        soc <= LEVEL2_SOC_FLOOR
        and shortfall_mw > 0
        and dwell_seconds >= LEVEL2_DWELL_SECONDS
    ):
        level2_reasons.append(f"soc={soc:.3f} <= {LEVEL2_SOC_FLOOR:.2f}")
    if level2_reasons:
        return {"level": 2, "reasons": level2_reasons, "escalate": True}

    if ratio >= LEVEL1_SHORTFALL_RATIO and dwell_seconds >= LEVEL1_DWELL_SECONDS:
        return {
            "level": 1,
            "reasons": [f"shortfall_ratio={ratio:.3f} >= {LEVEL1_SHORTFALL_RATIO:.2f}"],
            "escalate": False,
        }
    if (
        soc <= LEVEL2_SOC_FLOOR
        and shortfall_mw == 0
        and dwell_seconds >= LEVEL1_DWELL_SECONDS
    ):
        return {
            "level": 1,
            "reasons": [f"reserve_exhausted soc={soc:.3f} <= {LEVEL2_SOC_FLOOR:.2f}"],
            "escalate": False,
        }
    return {"level": 0, "reasons": [], "escalate": False}


def autonomous_actions(level: int, gap_mw: float, station_city: str) -> list[dict]:
    """返回当前越限等级允许自动执行的动作。"""

    if level == 0:
        return []
    if level == 1:
        return [{
            "action": "alert",
            "scope": "human_supervisor",
            "requires_approval": False,
            "note": f"{station_city} 缺口 {gap_mw:.3f} MW，一级越限仅上报人工主管",
        }]
    if level == 2:
        return [
            {
                "action": "shed_load",
                "scope": "city",
                "requires_approval": False,
                "note": "先斩后奏：二级缺额下允许直接切负荷，事后 30 秒内补报",
            },
            {
                "action": "storage_max_discharge",
                "scope": "storage",
                "requires_approval": False,
                "note": f"{station_city} 缺口 {gap_mw:.3f} MW，储能切换最大放电",
            },
            {
                "action": "notify_supervisor",
                "scope": "human_supervisor",
                "requires_approval": False,
                "note": f"{station_city} 二级越限已升级通知人工主管",
            },
        ]
    raise ValueError("level must be 0, 1, or 2")


def shed_load_mw(shortfall_mw: float, shed_fraction: float = 0.3) -> float:
    """计算切负荷量；默认只切 30%，给城市负荷保留缓冲。"""

    if not 0 < shed_fraction <= 1:
        raise ValueError("shed_fraction must be in the range (0, 1]")
    if shortfall_mw <= 0:
        return 0.0
    return _positive_zero(round(shortfall_mw * shed_fraction, 3))
