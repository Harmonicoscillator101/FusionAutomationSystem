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
from .events import EVENT_LABELS, InjectedEvent, generation_factor, load_factor, net_factor, storage_available
from . import frequency, grid
from .sites import STATIONS, station_aux_mw, station_by_id, station_net_mw


TICK_SECONDS = 0.5
CHARGE_POWER_FRACTION = 0.5      # 回充取额定放电功率的一半
CHARGE_EFFICIENCY = 0.93         # 回充效率，仅用于演示口径

# 储能时长档位：演示用 30 分钟能看到放空，真实电网侧储能按 2 小时系统。
STORAGE_PROFILES: dict[str, float] = {"demo30": 0.5, "real2h": 2.0}
STORAGE_PROFILE_LABELS: dict[str, str] = {"demo30": "30 分钟（演示）", "real2h": "2 小时（工程）"}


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
    aux_mw: float = 0.0
    gross_mw: float = 0.0
    phase: str | None = None
    actions: list[dict] = field(default_factory=list)
    events: deque = field(default_factory=lambda: deque(maxlen=40))
    last_update: float = 0.0
    storage_power_mw: float = 0.0
    exhausted: bool = False
    shed_ratio: float = 0.0


_lock = threading.Lock()
_runtimes: dict[str, StationRuntime] = {}
_events: list[InjectedEvent] = []
_started: float | None = None
_storage_profile = "demo30"
_frequency = frequency.FrequencyState()
_rocof_history: deque = deque(maxlen=400)
_online_gross: dict[str, float] = {}
_storage_headroom_mw = 0.0
_event_log: deque = deque(maxlen=60)
_auto_shed: dict[str, float] = {}   # “先斩后奏”自动切负荷比例，按站
_auto_shed_until: dict[str, float] = {}  # 自动切负荷到期时刻（monotonic），到期自动恢复负荷
_shed_ratio: float = 0.0
LEVEL_LABELS = {0: "正常", 1: "一级告警", 2: "二级紧急"}


def _demo_info() -> dict:
    """读取全系统演示会话状态（只读；演示模块不可用时返回未启动）。"""

    try:
        from .. import demo

        run = demo.run
    except Exception:
        return {"run_id": None, "active": False, "elapsed_seconds": None}
    if run is None:
        return {"run_id": None, "active": False, "elapsed_seconds": None}
    return {
        "run_id": run.id,
        "active": bool(run.active),
        "elapsed_seconds": round(max(0.0, monotonic() - run.started), 1) if run.active else None,
    }


def _mirror_to_demo(actor: str, text: str, device_id: str | None, station_id: str | None) -> None:
    """把能源侧事件写入当前活跃的全系统演示事件流，供 /mission 时间线展示。

    不在能源锁内调用：这里要拿数字孪生的 ``state_lock``，避免与 ``demo.stop_demo``
    （先拿 ``state_lock`` 再清能源事件）形成锁序反转。
    """

    try:
        from .. import demo
        from ..digital_twin import (
            current_state, device_metadata, state_lock, telemetry_device, utc_timestamp,
        )
    except Exception:
        return
    run = demo.run
    if run is None or not run.active:
        return
    now = monotonic()
    with state_lock:
        if run is None or not run.active:
            return
        frame = None
        if device_id:
            try:
                device = device_metadata(device_id)
                frame = telemetry_device(device, current_state(device), now, utc_timestamp())
            except Exception:
                frame = None
        snapshot = None
        if frame:
            snapshot = {
                "phase": frame["phase"],
                "revision": frame["revision"],
                "actual_inputs": frame["actual_inputs"],
                "gross_electric_mwe": frame["outputs"]["gross_electric_mwe"],
                "restart_locked": frame.get("demo", {}).get("fault", False),
            }
        run.events.append({
            "time_seconds": round(max(0.0, now - run.started), 3),
            "actor": actor,
            "event": text,
            "device_id": device_id,
            "snapshot": snapshot,
        })


def _profile_payload() -> dict:
    """构造档位说明；不加锁，调用方负责持锁。"""

    hours = STORAGE_PROFILES[_storage_profile]
    return {
        "profile": _storage_profile,
        "label": STORAGE_PROFILE_LABELS[_storage_profile],
        "hours": hours,
        "options": [
            {"profile": name, "label": STORAGE_PROFILE_LABELS[name], "hours": value}
            for name, value in STORAGE_PROFILES.items()
        ],
    }


def storage_profile() -> dict:
    """返回当前储能时长档位与各站容量口径。"""

    with _lock:
        return _profile_payload()


def set_storage_profile(name: str) -> dict:
    """切换储能时长档位。

    只改容量，不改 SOC：SOC 本身是比例量，换容量后同一 SOC 对应的能量按比例
    变化，这样切换时不会凭空造出或吃掉电量。已经锁存的 ``exhausted`` 也一并
    按新容量重算，避免 2 小时系统还挂着"已耗尽"。
    """

    global _storage_profile
    if name not in STORAGE_PROFILES:
        raise ValueError(f"unknown storage profile: {name}（可选 {', '.join(STORAGE_PROFILES)}）")
    hours = STORAGE_PROFILES[name]
    with _lock:
        _storage_profile = name
        for station in STATIONS:
            runtime = _runtimes.get(station.id)
            if runtime is None:
                continue
            runtime.capacity_mwh = round(station.storage_power_mw * hours, 4)
            if runtime.soc * runtime.capacity_mwh > 0.0005:
                runtime.exhausted = False
        return _profile_payload()


def _ensure_runtimes(now: float) -> None:
    """按配置顺序建立所有电站的初始运行态。"""

    global _started
    if _started is None:
        _started = now
    if not _runtimes:
        hours = STORAGE_PROFILES[_storage_profile]
        for station in STATIONS:
            _runtimes[station.id] = StationRuntime(
                station_id=station.id,
                soc=0.9,
                capacity_mwh=round(station.storage_power_mw * hours, 4),
                contracted_load_mw=station.city_load_mw,
                storage_power_mw=station.storage_power_mw,
                last_update=now,
            )


def step(
    now: float,
    device_gross_mw: dict[str, float],
    phases: dict[str, str] | None = None,
    device_aux_mw: dict[str, float] | None = None,
) -> None:
    """推进一次由调用方提供时间戳的能源平衡计算。

    ``phases`` 是各装置当前运行阶段（如 flat_top / ramp_up），用于按阶段扣掉
    装置自身的回环功率；缺省时按设计工况计算，与旧口径一致。
    """

    global _frequency, _online_gross, _storage_headroom_mw
    with _lock:
        first_step = not _runtimes
        _ensure_runtimes(now)
        _purge_auto_shed(now)
        _events[:] = [event for event in _events if not event.expired(now)]
        elapsed = now - (_started if _started is not None else now)
        net_by_station: dict[str, float] = {}
        demand_by_station: dict[str, float] = {}
        online_gross: dict[str, float] = {}
        storage_headroom = 0.0
        for station in STATIONS:
            rt = _runtimes[station.id]
            raw = {device_id: device_gross_mw.get(device_id, 0.0) for device_id in station.devices}
            gen_factor, cut = generation_factor(_events, now, station.id)
            effective = {
                device_id: (0.0 if device_id in cut else value * gen_factor)
                for device_id, value in raw.items()
            }
            online_gross.update(effective)
            net = station_net_mw(station, effective, phases) * net_factor(_events, now, station.id)
            if device_aux_mw is not None:
                rt.aux_mw = round(sum(device_aux_mw.get(device_id, 0.0) for device_id in station.devices), 4)
            else:
                rt.aux_mw = station_aux_mw(station, effective, phases)
            rt.gross_mw = sum(effective.values())
            rt.phase = next((phases[device_id] for device_id in station.devices if phases and device_id in phases), None)
            base = station.city_load_mw
            if rt.contracted_load_mw <= 0.0:
                rt.contracted_load_mw = base
            elif rt.contracted_load_mw < base:
                rt.contracted_load_mw = min(base, rt.contracted_load_mw * 1.005)
            else:
                rt.contracted_load_mw = max(0.0, rt.contracted_load_mw * 0.998)
            rt.shed_ratio = _auto_shed.get(station.id, 0.0)
            demand = city_load_mw(rt.contracted_load_mw, elapsed) * load_factor(_events, now, station.id)
            demand *= 1.0 - rt.shed_ratio
            rt.net_mw = net
            rt.demand_mw = demand
            net_by_station[station.id] = net
            demand_by_station[station.id] = demand
            if storage_available(_events, now, station.id) and rt.soc > 0.0:
                storage_headroom += rt.storage_power_mw

        # 频率环只吃“同步机组出力 − 负荷”中**上级电网吃不下的那部分**：
        # 联络线按异步互联处理，不提供惯量，只能吃 ±POOL_SUPPORT_MW 的刚性支援。
        raw_imbalance = sum(net_by_station.values()) - sum(demand_by_station.values())
        pool_take = max(-grid.POOL_SUPPORT_MW, min(grid.POOL_SUPPORT_MW, raw_imbalance))
        imbalance = raw_imbalance - pool_take
        _online_gross = dict(online_gross)
        _storage_headroom_mw = storage_headroom
        if not first_step:
            _frequency = frequency.step(
                _frequency, imbalance, online_gross, storage_headroom, TICK_SECONDS
            )
            _rocof_history.append(_frequency.rocof_hz_s)

        settled = grid.settle(grid.injections_from(net_by_station, demand_by_station))
        notifications: list[tuple[str, str | None, str]] = []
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
            previous_level = rt.level
            if verdict["level"] != rt.level:
                rt.events.append(
                    {
                        "time_seconds": round(max(0.0, elapsed), 3),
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
            # 站级二级处置不只发生在 signal 时刻：级联/连锁事件可能把其他站
            # （尤其是纯受电站）拖入二级缺口，这里每拍检查并立即先斩后奏切负荷 30%。
            if verdict["level"] >= 2 and station.id not in _auto_shed:
                # N9：切负荷持续时间跟随当前最早的活跃扰动（注入事件或数字孪生外部故障），
                # 不再取“全网最长事件”或用 30 秒默认值把 8 秒故障拉成 31 秒。
                candidates = [event.remaining(now) for event in _events if not event.expired(now)]
                try:
                    from .. import digital_twin

                    with digital_twin.state_lock:
                        for dev_state in digital_twin.states.values():
                            if dev_state.external_fault is not None and dev_state.external_fault_until > now:
                                candidates.append(dev_state.external_fault_until - now)
                except Exception:  # noqa: BLE001 - 读不到外部故障时仍用已收集的候选
                    pass
                remaining_span = min(candidates) if candidates else 10.0
                span = max(2.0, remaining_span + 0.5)
                _auto_shed[station.id] = 0.30
                _auto_shed_until[station.id] = now + span
                _event_log.append({
                    "time_seconds": round(max(0.0, elapsed), 3),
                    "kind": "agent",
                    "station_id": station.id,
                    "device_id": station.devices[0] if station.devices else None,
                    "text": (
                        f"{station.city} 站级升至二级紧急，Agent 先斩后奏：自动切负荷 30%，"
                        f"{span:g} 秒内随异常结束自动恢复负荷，事后补报。"
                    ),
                    "severity": "alarm",
                })
            if verdict["level"] != previous_level and not first_step:
                new_level = verdict["level"]
                if new_level > 0 and new_level > previous_level:
                    action = rt.actions[0]["note"] if rt.actions else ""
                    text = (
                        f"{station.city} 站级告警升至{LEVEL_LABELS.get(new_level, new_level)}："
                        f"缺口 {metrics['shortfall_mw']:.2f} MW"
                        + (f"，建议{action}" if action else "")
                    )
                    severity = "alarm" if new_level == 2 else "warn"
                elif new_level == 0 and previous_level > 0:
                    text = f"{station.city} 缺口消失，站级告警回落至正常"
                    severity = "ok"
                else:
                    text = None
                if text:
                    device_id = station.devices[0] if station.devices else None
                    _event_log.append({
                        "time_seconds": round(max(0.0, elapsed), 3),
                        "kind": "level_change",
                        "station_id": station.id,
                        "device_id": device_id,
                        "text": text,
                        "severity": severity,
                    })
                    notifications.append((text, device_id, station.id, new_level))
            if capacity > 0:
                if metrics["exhausted"]:
                    # 触底后锁存，直到本拍不缺电才解除，避免 0↔1% 的锯齿。
                    rt.exhausted = True
                if metrics["gap_mw"] <= 0 and storage_on:
                    rt.exhausted = False
                    charge_mw = power * CHARGE_POWER_FRACTION
                    gain = charge_mw * CHARGE_EFFICIENCY * (TICK_SECONDS / 3600.0) / capacity
                    rt.soc = min(1.0, rt.soc + gain)
    if notifications:
        # 多站同时升降时只向 Mission 播报最重的一条，其余合并计数，避免一次刷屏 7 条
        worst = max(notifications, key=lambda item: item[3])
        text, device_id, station_id, _level = worst
        if len(notifications) > 1:
            text = f"{text}（另有 {len(notifications) - 1} 站同步告警）"
        _mirror_to_demo("能源子 Agent", text, device_id, station_id)


def snapshot() -> dict:
    """返回当前运行态的稳定副本，未初始化时返回空快照。"""

    with _lock:
        if not _runtimes:
            return {
                "tick_seconds": TICK_SECONDS,
                "stations": [],
                "demo": _demo_info(),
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
        raw_imbalance = sum(net_by_station.values()) - sum(demand_by_station.values())
        imbalance = raw_imbalance - max(-grid.POOL_SUPPORT_MW, min(grid.POOL_SUPPORT_MW, raw_imbalance))
        freq = frequency.snapshot(_frequency, imbalance, _online_gross, _storage_headroom_mw)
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
                    "aux_mw": round(rt.aux_mw, 3),
                    "gross_mw": round(rt.gross_mw, 3),
                    "net_fraction": station.net_fraction,
                    "phase": rt.phase,
                    "shed_ratio": round(rt.shed_ratio, 3),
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
            "demo": _demo_info(),
            "frequency": freq,
            "storage_profile": {
                "profile": _storage_profile,
                "label": STORAGE_PROFILE_LABELS[_storage_profile],
                "hours": STORAGE_PROFILES[_storage_profile],
            },
            "totals": {
                "shortfall_mw": round(sum(item["shortfall_mw"] for item in stations), 3),
                "demand_mw": round(sum(item["demand_mw"] for item in stations), 3),
                "net_mw": round(sum(item["net_mw"] for item in stations), 3),
                "aux_mw": round(sum(item["aux_mw"] for item in stations), 3),
                "max_level": max([item["level"] for item in stations] + [freq["level"]]),
                "station_count": len(stations),
                "active_event_count": len(_events),
                "curtailed_mw": settled["curtailed_mw"],
                "unmet_mw": settled["unmet_total_mw"],
                "grid_iterations": settled["iterations"],
                "grid_residual_mw": settled["residual_mw"],
                "grid_loops": settled["loop_count"],
            },
            "pool": settled["pool"],
        }


def _node_label(node_id: str) -> str:
    if node_id == grid.POOL_ID:
        return "上级电网"
    try:
        return station_by_id(node_id).city
    except KeyError:
        return node_id


def _design_gross_mw(uniform_dt: bool = False) -> dict[str, float]:
    """四台聚变装置的设计毛电。

    ``uniform_dt=False``：各装置按自己的出厂默认参数（tokamak-02 是 D–³He 10/35/16 → 0.039 MW）；
    ``uniform_dt=True``：四台统一按 D–T 基准工况 8/15/12（两台托卡马克各 0.802 MW）。
    """

    from .. import digital_twin
    from ..plasma import PlasmaInputs, calculate_outputs, equilibrium_volumes

    gross: dict[str, float] = {}
    for device_id, meta in digital_twin.DEVICES.items():
        model = meta.get("model")
        defaults = meta.get("defaults")
        if not model or not defaults:
            continue
        params = {"fuel": "dt", "te": 8.0, "ti": 15.0, "ne": 12.0} if uniform_dt else defaults
        outputs = calculate_outputs(PlasmaInputs.model_validate(params), equilibrium_volumes(model))
        gross[device_id] = round(outputs["gross_electric_mwe"], 4)
    return gross


def _settle_lines(net_by_station: dict[str, float], demand_by_station: dict[str, float]) -> tuple[dict, dict]:
    settled = grid.settle(grid.injections_from(net_by_station, demand_by_station))
    top = max(settled["lines"], key=lambda item: item["loading"])
    return settled, {
        "max_loading": top["loading"],
        "max_loading_line": f"{_node_label(top['a'])}—{_node_label(top['b'])}",
        "max_loading_pair": [top["a"], top["b"]],
    }


def health() -> dict:
    """由代码实时算出的关键数字，供文档、答辩与 /api/energy/agent 自报引用。

    以前说明文档里的“弃电约 0.71 MW”“最高负载是深圳受电通道”是手写的，
    站点缩为六站后没有同步；这里把同一口径的实测值直接暴露出来，避免再漂移。
    """

    snap = snapshot()
    rows = snap.get("stations", [])
    result: dict = {
        "basis": "当前运行态：各装置实时毛电与阶段、各城市当前负荷、当前生效的注入事件",
        "storage_profile": snap.get("storage_profile", {}).get("profile"),
    }
    if rows:
        net_by = {row["id"]: row["net_mw"] for row in rows}
        demand_by = {row["id"]: row["demand_mw"] for row in rows}
        settled, line_info = _settle_lines(net_by, demand_by)
        result.update({
            "curtailed_mw": settled["curtailed_mw"],
            "unmet_mw": settled["unmet_total_mw"],
            "max_loading": line_info["max_loading"],
            "max_loading_line": line_info["max_loading_line"],
            "max_loading_pair": line_info["max_loading_pair"],
        })
        storage_rows = [row for row in rows if row.get("storage_energy_mwh", 0) > 0]
        if storage_rows:
            worst = min(storage_rows, key=lambda row: row["soc"])
            soc = float(worst["soc"])
            gain_per_tick = (
                float(worst["storage_power_mw"]) * CHARGE_POWER_FRACTION * CHARGE_EFFICIENCY
                * (TICK_SECONDS / 3600.0) / float(worst["storage_energy_mwh"])
            )
            eta = round((1.0 - soc) / gain_per_tick * TICK_SECONDS, 1) if soc < 1.0 and gain_per_tick > 0 else 0.0
            result.update({
                "soc_min": soc,
                "soc_min_station": worst["id"],
                "soc_min_city": worst["city"],
                "soc_charge_gain_per_tick": round(gain_per_tick, 6),
                "soc_charge_eta_seconds": eta,
                "charge_basis": "SOC 从当前值起按额定放电功率的 50%、回充效率 0.93 回充至 100% 的线性外推（仅当该站储能未退出运行）",
            })
    # 设计工况（参考工况）：四台装置平顶出力、无注入事件，负荷分别取日周期谷时与峰时
    try:
        def _reference_for(uniform_dt: bool) -> dict:
            gross = _design_gross_mw(uniform_dt)
            phases = {device_id: "flat_top" for device_id in gross}
            ref_net = {station.id: station_net_mw(station, gross, phases) for station in STATIONS}

            def _eval(elapsed_seconds: float) -> dict:
                demand = {station.id: city_load_mw(station.city_load_mw, elapsed_seconds) for station in STATIONS}
                settled, line_info = _settle_lines(ref_net, demand)
                return {
                    "curtailed_mw": settled["curtailed_mw"],
                    "unmet_mw": settled["unmet_total_mw"],
                    "max_loading": line_info["max_loading"],
                    "max_loading_line": line_info["max_loading_line"],
                }

            return {
                "design_gross_mw": gross,
                "design_net_mw": ref_net,
                "load_valley_elapsed_0": _eval(0.0),
                "load_peak_elapsed_21600": _eval(21600.0),
            }

        default_ref = _reference_for(False)
        uniform_ref = _reference_for(True)
        result["reference"] = {
            "definition": (
                "参考工况：四台装置平顶(flat_top)出力并网、无注入事件；负荷取日周期谷时(elapsed=0 s)与峰时(elapsed=21600 s)。"
                "default_design = 各装置出厂默认参数（tokamak-02 为 D–³He 10/35/16 → 0.039 MW）；"
                "uniform_dt = 四台统一按 D–T 基准工况 8/15/12（两台托卡马克各 0.802 MW）"
            ),
            "default_design": default_ref,
            "uniform_dt": uniform_ref,
        }
    except Exception as exc:  # noqa: BLE001 - 健康字段失败不应拖垮主接口
        result["reference"] = {"error": str(exc)}
    result["baseline_source"] = "design_defaults"
    try:
        from .. import digital_twin

        active_now = monotonic()
        pulses_active: list[str] = []
        with digital_twin.state_lock:
            for device_id, dev_state in digital_twin.states.items():
                pulse = dev_state.pulse
                if pulse is None:
                    continue
                phase, _ = pulse.phase(pulse.elapsed(active_now))
                if phase not in ("complete", "idle"):
                    pulses_active.append(device_id)
        result["pulses_active"] = sorted(pulses_active)
    except Exception:  # noqa: BLE001 - 健康字段失败不应拖垮主接口
        result["pulses_active"] = []
    return result


def reset_demo() -> dict:
    """演示归零：清事件日志 / 自动切负荷 / 运行态，SOC 回到 0.9，下一个 tick 重新计时。"""

    global _started, _frequency, _online_gross, _storage_headroom_mw
    with _lock:
        _runtimes.clear()
        _events.clear()
        _event_log.clear()
        _auto_shed.clear()
        _auto_shed_until.clear()
        _started = None
        _frequency = frequency.FrequencyState()
        _rocof_history.clear()
        _online_gross = {}
        _storage_headroom_mw = 0.0
    # N10：归零后立即推进一拍，避免紧接着读 /api/energy/agent 或 health 时
    # 出现 curtailed_mw=null / stations=[] 的空窗。
    try:
        _tick_once()
    except Exception:  # noqa: BLE001 - 首拍失败不应让归零接口报错，后台循环会继续推进
        pass
    return {"status": "reset", "message": "演示运行态已归零：事件、自动切负荷、SOC（回到 0.9）与运行计时全部重置。"}


def _tick_once() -> None:
    """执行一次实时循环；延迟导入避免 runtime 与 routes 循环导入。"""

    now = monotonic()
    from .routes import current_device_measurements

    measurements = current_device_measurements()
    step(
        now,
        {device_id: row["gross_mw"] for device_id, row in measurements.items()},
        {device_id: row["phase"] for device_id, row in measurements.items() if row["phase"]},
        {device_id: row.get("aux_mw", 0.0) for device_id, row in measurements.items()},
    )


async def energy_loop() -> None:
    """按固定节拍在线推进能源平衡。"""

    while True:
        await anyio.sleep(TICK_SECONDS)
        await anyio.to_thread.run_sync(_tick_once)


def _reset_for_tests() -> None:
    """仅测试使用：清空全部运行态和起始时间。"""

    global _started, _frequency, _storage_profile, _online_gross, _storage_headroom_mw
    with _lock:
        _runtimes.clear()
        _events.clear()
        _event_log.clear()
        _auto_shed.clear()
        _auto_shed_until.clear()
        _started = None
        _storage_profile = "demo30"
        _frequency = frequency.FrequencyState()
        _rocof_history.clear()
        _online_gross = {}
        _storage_headroom_mw = 0.0


def _record_injection(event: InjectedEvent, now: float) -> str:
    """在能源事件日志里记一笔注入，并把同样的话同步给全系统演示时间线。"""

    with _lock:
        elapsed = now - (_started if _started is not None else now)
        text = f"注入 {EVENT_LABELS.get(event.kind, event.kind)} · {event.station_id}"
        try:
            from .sites import station_by_id

            text = f"注入 {EVENT_LABELS.get(event.kind, event.kind)} · {station_by_id(event.station_id).city}"
        except KeyError:
            pass
        if event.kind == "device_trip" and event.device_id:
            text += f"（{event.device_id}）"
        text += f"，持续 {event.duration_seconds:g} 秒"
        _event_log.append({
            "time_seconds": round(max(0.0, elapsed), 3),
            "kind": event.kind,
            "station_id": event.station_id,
            "device_id": event.device_id,
            "text": text,
            "severity": "inject",
        })
    if event.kind == "device_trip" and event.device_id:
        # 让装置侧（数字孪生 / AI Mission）同步进入外部故障态，而不是只有能源页单方面归零
        try:
            from ..digital_twin import set_external_fault

            set_external_fault(
                event.device_id,
                reason="energy:device_trip",
                until=now + event.duration_seconds,
                station_id=event.station_id,
            )
        except Exception:
            pass
    _mirror_to_demo("能源子 Agent", text, event.device_id, event.station_id)
    return text


def inject(event: InjectedEvent) -> None:
    """加入一个扰动；过期清理由下一次 step 负责。"""

    with _lock:
        _events.append(event)
    _record_injection(event, monotonic())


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
        outcome = "replaced" if replaced else "added"
    _record_injection(event, now)
    return outcome


def active_events(now: float) -> list[InjectedEvent]:
    """返回当前未过期事件的拷贝。"""

    with _lock:
        return [event for event in _events if not event.expired(now)]


def recent_events(limit: int = 20) -> list[dict]:
    """返回能源侧最近事件（注入与站级告警变化），按时间先后。"""

    with _lock:
        return [dict(item) for item in list(_event_log)[-limit:]]


def clear_events() -> int:
    """撤销当前全部注入扰动，返回被清掉的事件数（全系统演示停止时调用）。"""

    with _lock:
        count = len(_events)
        _events.clear()
        _auto_shed.clear()
        _auto_shed_until.clear()
        return count


def _purge_auto_shed(now: float | None = None) -> None:
    """调用方需持有 _lock：到期即撤销自动切负荷，避免异常结束后负荷永久偏低。"""
    reference = monotonic() if now is None else now
    expired = [sid for sid, until in _auto_shed_until.items() if reference >= until]
    for sid in expired:
        _auto_shed.pop(sid, None)
        _auto_shed_until.pop(sid, None)


def started_at() -> float | None:
    with _lock:
        return _started


def set_auto_shed(station_id: str, ratio: float, duration_seconds: float | None = None) -> float:
    """“先斩后奏”：为某站设置自动切负荷比例（0–0.5），下一拍生效。

    ``duration_seconds`` 给定时到期自动恢复负荷；缺省按 30 秒。
    """

    with _lock:
        _purge_auto_shed()
        ratio = max(0.0, min(0.5, ratio))
        if ratio <= 0.0:
            _auto_shed.pop(station_id, None)
            _auto_shed_until.pop(station_id, None)
        else:
            now = monotonic()
            span = 30.0 if duration_seconds is None else max(1.0, float(duration_seconds))
            until = now + span
            existing_until = _auto_shed_until.get(station_id)
            if station_id in _auto_shed and existing_until is not None and existing_until > now:
                # 已有生效中的切负荷：不因后续较短/较轻的方案提前恢复负荷或降低切负荷比例
                ratio = max(_auto_shed[station_id], ratio)
                until = max(existing_until, until)
            _auto_shed[station_id] = ratio
            _auto_shed_until[station_id] = until
        return ratio


def auto_shed_state() -> dict[str, float]:
    with _lock:
        _purge_auto_shed()
        return dict(_auto_shed)


def note_agent_event(text: str, device_id: str | None = None, station_id: str | None = None, severity: str = "info") -> None:
    """把 Agent 的播报写入能源事件日志并同步到 Mission 时间线。"""

    now = monotonic()
    with _lock:
        elapsed = now - (_started if _started is not None else now)
        _event_log.append({
            "time_seconds": round(max(0.0, elapsed), 3),
            "kind": "agent",
            "station_id": station_id,
            "device_id": device_id,
            "text": text,
            "severity": severity,
        })
    _mirror_to_demo("能源统筹 Agent", text, device_id, station_id)
