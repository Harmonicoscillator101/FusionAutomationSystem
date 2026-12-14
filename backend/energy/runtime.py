"""电站运行态与平衡算法循环。

本模块持有站点运行态，包括 SOC、越限持续时间和动作记录，是整个项目里
唯一带可变全局状态的地方，因此所有访问都必须用锁保护。所有判定逻辑仍
委托给 balance.py，本模块不重复实现阈值。
"""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass, field
from time import monotonic

import anyio

from .balance import (
    autonomous_actions,
    city_load_mw,
    classify_level,
    dispatch_metrics,
)
from .events import InjectedEvent, generation_factor, load_factor, net_factor, storage_available
from . import grid
from .sites import STATIONS, station_net_mw


TICK_SECONDS = 0.5
CHARGE_POWER_FRACTION = 0.5      # 回充取额定放电功率的一半
CHARGE_EFFICIENCY = 0.93         # 回充效率，仅用于演示口径


@dataclass
class StationRuntime:
    station_id: str
    soc: float
    capacity_mwh: float
    contracted_load_mw: float = 0.0
    dwell_seconds: float = 0.0
    level: int = 0
    shortfall_mw: float = 0.0
    delivered_mw: float = 0.0
    demand_mw: float = 0.0
    net_mw: float = 0.0
    actions: list[dict] = field(default_factory=list)
    events: deque = field(default_factory=lambda: deque(maxlen=40))
    last_update: float = 0.0
    storage_power_mw: float = 0.0
    exhausted: bool = False


_lock = threading.Lock()
_runtimes: dict[str, StationRuntime] = {}
_events: list[InjectedEvent] = []
_started: float | None = None


def _ensure_runtimes(now: float) -> None:
    """按配置顺序建立所有电站的初始运行态。"""

    global _started
    if _started is None:
        _started = now
    if not _runtimes:
        for station in STATIONS:
            _runtimes[station.id] = StationRuntime(
                station_id=station.id,
                soc=0.9,
                capacity_mwh=station.storage_energy_mwh,
                contracted_load_mw=station.city_load_mw,
                storage_power_mw=station.storage_power_mw,
                last_update=now,
            )


def step(now: float, device_gross_mw: dict[str, float]) -> None:
    """推进一次由调用方提供时间戳的能源平衡计算。"""

    with _lock:
        first_step = not _runtimes
        _ensure_runtimes(now)
        _events[:] = [event for event in _events if not event.expired(now)]
        elapsed = now - (_started if _started is not None else now)
        net_by_station: dict[str, float] = {}
        demand_by_station: dict[str, float] = {}
        for station in STATIONS:
            rt = _runtimes[station.id]
            raw = {device_id: device_gross_mw.get(device_id, 0.0) for device_id in station.devices}
            gen_factor, cut = generation_factor(_events, now, station.id)
            effective = {
                device_id: (0.0 if device_id in cut else value * gen_factor)
                for device_id, value in raw.items()
            }
            net = station_net_mw(station, effective) * net_factor(_events, now, station.id)
            base = station.city_load_mw
            if rt.contracted_load_mw <= 0.0:
                rt.contracted_load_mw = base
            elif rt.contracted_load_mw < base:
                rt.contracted_load_mw = min(base, rt.contracted_load_mw * 1.005)
            else:
                rt.contracted_load_mw = max(0.0, rt.contracted_load_mw * 0.998)
            demand = city_load_mw(rt.contracted_load_mw, elapsed) * load_factor(_events, now, station.id)
            rt.net_mw = net
            rt.demand_mw = demand
            net_by_station[station.id] = net
            demand_by_station[station.id] = demand

        settled = grid.settle(grid.injections_from(net_by_station, demand_by_station))
        for station in STATIONS:
            rt = _runtimes[station.id]
            available = rt.net_mw + settled["stations"][station.id]["import_mw"]
            storage_on = storage_available(_events, now, station.id)
            capacity = rt.capacity_mwh if storage_on else 0.0
            power = rt.storage_power_mw if storage_on else 0.0
            metrics = dispatch_metrics(
                available, rt.demand_mw, rt.soc, capacity, power, TICK_SECONDS
            )
            # 越限只在确有缺口或储能触底时累积，恢复供需后必须清零。
            if (metrics["shortfall_mw"] > 0 or metrics["soc"] <= 0.15) and not first_step:
                rt.dwell_seconds += TICK_SECONDS
            else:
                rt.dwell_seconds = 0.0
            verdict = classify_level(
                metrics["shortfall_mw"], demand, metrics["soc"], rt.dwell_seconds
            )
            if verdict["level"] != rt.level:
                rt.events.append(
                    {
                        "time_seconds": round(elapsed, 3),
                        "level": verdict["level"],
                        "reasons": verdict["reasons"],
                    }
                )
            rt.level = verdict["level"]
            rt.shortfall_mw = metrics["shortfall_mw"]
            rt.delivered_mw = metrics["delivered_mw"]
            rt.soc = metrics["soc"]
            rt.last_update = now
            rt.actions = autonomous_actions(verdict["level"], metrics["gap_mw"], station.city)
            if capacity > 0:
                if metrics["exhausted"]:
                    # 触底后锁存，直到本拍不缺电才解除，避免 0↔1% 的锯齿。
                    rt.exhausted = True
                if metrics["gap_mw"] <= 0 and storage_on:
                    rt.exhausted = False
                    charge_mw = power * CHARGE_POWER_FRACTION
                    gain = charge_mw * CHARGE_EFFICIENCY * (TICK_SECONDS / 3600.0) / capacity
                    rt.soc = min(1.0, rt.soc + gain)


def snapshot() -> dict:
    """返回当前运行态的稳定副本，未初始化时返回空快照。"""

    with _lock:
        if not _runtimes:
            return {
                "tick_seconds": TICK_SECONDS,
                "stations": [],
                "totals": {
                    "shortfall_mw": 0.0,
                    "demand_mw": 0.0,
                    "net_mw": 0.0,
                    "max_level": 0,
                    "station_count": 0,
                    "active_event_count": 0,
                },
            }
        net_by_station = {station.id: _runtimes[station.id].net_mw for station in STATIONS}
        demand_by_station = {station.id: _runtimes[station.id].demand_mw for station in STATIONS}
        settled = grid.settle(grid.injections_from(net_by_station, demand_by_station))
        stations = []
        for station in STATIONS:
            rt = _runtimes[station.id]
            stations.append(
                {
                    "id": station.id,
                    "name": station.name,
                    "city": station.city,
                    "level": rt.level,
                    "soc": round(rt.soc, 4),
                    "storage_power_mw": round(rt.storage_power_mw, 3),
                    "storage_energy_mwh": round(rt.capacity_mwh, 3),
                    "exhausted": rt.exhausted,
                    "dwell_seconds": round(rt.dwell_seconds, 3),
                    "net_mw": round(rt.net_mw, 3),
                    "demand_mw": round(rt.demand_mw, 3),
                    "shortfall_mw": round(rt.shortfall_mw, 3),
                    "delivered_mw": round(rt.delivered_mw, 3),
                    "actions": [dict(action) for action in rt.actions],
                    "recent_events": [dict(event) for event in list(rt.events)[-5:]],
                    "active_events": [event.kind for event in _events if event.station_id == station.id],
                    "import_mw": settled["stations"][station.id]["import_mw"],
                    "export_mw": settled["stations"][station.id]["export_mw"],
                    "unmet_mw": settled["stations"][station.id]["unmet_mw"],
                }
            )
        return {
            "tick_seconds": TICK_SECONDS,
            "stations": stations,
            "totals": {
                "shortfall_mw": round(sum(item["shortfall_mw"] for item in stations), 3),
                "demand_mw": round(sum(item["demand_mw"] for item in stations), 3),
                "net_mw": round(sum(item["net_mw"] for item in stations), 3),
                "max_level": max(item["level"] for item in stations),
                "station_count": len(stations),
                "active_event_count": len(_events),
                "curtailed_mw": settled["curtailed_mw"],
                "unmet_mw": settled["unmet_total_mw"],
            },
            "pool": settled["pool"],
        }


def _tick_once() -> None:
    """执行一次实时循环；延迟导入避免 runtime 与 routes 循环导入。"""

    now = monotonic()
    from .routes import current_device_gross_mw

    step(now, current_device_gross_mw())


async def energy_loop() -> None:
    """按固定节拍在线推进能源平衡。"""

    while True:
        await anyio.sleep(TICK_SECONDS)
        await anyio.to_thread.run_sync(_tick_once)


def _reset_for_tests() -> None:
    """仅测试使用：清空全部运行态和起始时间。"""

    global _started
    with _lock:
        _runtimes.clear()
        _events.clear()
        _started = None


def inject(event: InjectedEvent) -> None:
    """加入一个扰动；过期清理由下一次 step 负责。"""

    with _lock:
        _events.append(event)


MAX_ACTIVE_EVENTS = 3


def upsert(event: InjectedEvent) -> str:
    """同站同类事件替换、其余保留；活跃事件超过上限时抛 ValueError。

    返回 ``"replaced"``（覆盖了同类事件）或 ``"added"``。这样注入按钮被连点
    不会把负荷叠成 2.25 倍，也不会出现 5 个扰动同时生效的演示事故。
    """

    now = monotonic()
    with _lock:
        _events[:] = [item for item in _events if not item.expired(now)]
        kept = [item for item in _events if not (item.station_id == event.station_id and item.kind == event.kind)]
        replaced = len(kept) != len(_events)
        if len(kept) >= MAX_ACTIVE_EVENTS:
            raise ValueError(f"同时最多 {MAX_ACTIVE_EVENTS} 个活跃扰动，请等待现有事件结束")
        _events[:] = kept + [event]
        return "replaced" if replaced else "added"


def active_events(now: float) -> list[InjectedEvent]:
    """返回当前未过期事件的拷贝。"""

    with _lock:
        return [event for event in _events if not event.expired(now)]
