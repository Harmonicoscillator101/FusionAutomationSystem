"""Shared device demonstration and a site-level power summary."""

from collections import deque
from dataclasses import dataclass, field
from time import monotonic
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .digital_twin import (
    DEVICES, RECIRC_RATE_BY_TYPE, SAMPLE_INTERVAL_SECONDS, DeviceState, clear_external_faults_locked,
    current_state, device_metadata, state_lock, telemetry_device, utc_timestamp,
)
from .plasma import calculate_outputs, equilibrium_volumes
from .tokamak_pulse import RAMP_UP_SECONDS, TokamakPulse


router = APIRouter(prefix="/api/demo")
FAULT_DEVICE = "tokamak-01"
CITY_NAME = "示范城市"
VIRTUAL_GRID_POINT = "虚拟并网点"
PRESET_DEMAND_FRACTION = 0.95
PROTECTIVE_RAMP_SECONDS = 3
TICK_SECONDS = SAMPLE_INTERVAL_SECONDS
HISTORY_SECONDS = 90
WARNING_SECONDS = 5
MOCK_SIGNAL_RISE_SECONDS = 6
MOCK_WARNING_THRESHOLD = 0.35
MOCK_PROTECTION_THRESHOLD = 0.70
MOCK_PROTECTION_DWELL_SECONDS = 1
TearingSeverity = Literal["warning", "protection"]


class DemandSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    demand_mw: Annotated[float, Field(ge=0, le=1000, allow_inf_nan=False)] | None = None


class DemoStartSettings(DemandSettings):
    scenario: Literal["manual", "auto_tearing_mode"] = "manual"


@dataclass
class TearingModeEvent:
    device_id: str
    source: Literal["operator", "agent"]
    id: str = field(default_factory=lambda: uuid4().hex)
    warning_until: float | None = None
    severity: TearingSeverity = "warning"


@dataclass
class DemoRun:
    id: str
    started: float
    demand_mw: float
    demand_mode: Literal["preset", "manual"]
    sampled_at: float
    active: bool = True
    fault_at: float | None = None
    fault_output_logged: bool = False
    scenario: Literal["manual", "auto_tearing_mode"] = "manual"
    tearing_mode: TearingModeEvent | None = None
    mock_signal: float = 0.0
    mock_threshold_since: float | None = None
    # Real-Agent orchestration state.  ``ai_auto_defer`` is only enabled by
    # the live supervisor while it is actively managing an automatic run; a
    # deadline lets deterministic Mock detection recover if the worker stops.
    ai_takeover: bool = False
    ai_auto_defer: bool = False
    ai_auto_deadline: float = 0.0
    ai_auto_disabled: bool = False
    events: list[dict] = field(default_factory=list)
    history: deque[tuple[float, float, float]] = field(default_factory=lambda: deque(maxlen=200))
    latest: dict = field(default_factory=dict)

    def log(
        self, now: float, actor: str, event: str, frame: dict | None = None,
        incident: TearingModeEvent | None = None, ai: dict | None = None,
    ):
        self.events.append({
            "time_seconds": now - self.started, "actor": actor, "event": event,
            "device_id": frame["device"]["id"] if frame else None,
            **({
                "event_id": incident.id, "source": incident.source, "severity": incident.severity,
            } if incident else {}),
            "snapshot": {
                "phase": frame["phase"], "revision": frame["revision"],
                "actual_inputs": frame["actual_inputs"],
                "gross_electric_mwe": frame["outputs"]["gross_electric_mwe"],
                "net_electric_mwe": frame["outputs"]["net_electric_mwe"],
                "restart_locked": frame.get("demo", {}).get("fault", False),
            } if frame else None,
            **({"ai": ai} if ai else {}),
        })


run: DemoRun | None = None


def attached_devices():
    devices = [device_metadata(device_id) for device_id in DEVICES]
    return [(device, current_state(device)) for device in devices]


def estimated_device_net_mw(device, state) -> float:
    """按装置设定估算平顶/稳态净出力；托卡马克取平顶，不计脉冲占空比。"""

    gross = calculate_outputs(state.inputs, equilibrium_volumes(device["model"]))["gross_electric_mwe"]
    recirc = RECIRC_RATE_BY_TYPE.get(device["type"], 0.050)
    return round(gross * (1.0 - recirc), 4)


def preset_demand(devices):
    """预设需求 = 演示启动时全部装置预计总净出力的 95%。"""

    net = sum(estimated_device_net_mw(device, state) for device, state in devices)
    return round(net * PRESET_DEMAND_FRACTION, 3)


def demand_value(settings: DemandSettings | None, devices):
    if settings is not None and settings.demand_mw is not None:
        return settings.demand_mw, "manual"
    return preset_demand(devices), "preset"


def standby_summary():
    return {
        "run_id": run.id if run else None, "active": False,
        "devices": [device_metadata(device_id) for device_id in DEVICES],
        "preset_demand_mw": preset_demand(attached_devices()),
    }


def start_cycle(state: DeviceState, at: float):
    state.pulse = TokamakPulse.start(at, state.inputs)
    state.demo_cycle += 1
    state.record_change()


def connect_device(session: DemoRun, device, state: DeviceState, now: float):
    state.demo_run_id = session.id
    state.demo_cycle = 0
    state.demo_fault = False
    if device["type"] == "tokamak":
        if state.pulse and state.pulse.elapsed(now) < state.pulse.duration:
            state.demo_cycle = 1
            state.record_change()
        else:
            start_cycle(state, now)
    else:
        state.record_change()


def start_tearing_warning(
    session: DemoRun, frame, now: float, source: Literal["operator", "agent"],
    *, event_id: str | None = None, message: str | None = None, ai: dict | None = None,
):
    incident = TearingModeEvent(
        frame["device"]["id"], source,
        **({"id": event_id} if event_id else {}),
        warning_until=now + WARNING_SECONDS if source == "operator" else None,
    )
    session.tearing_mode = incident
    default_message = ("操作员注入轻度撕裂模信号。" if source == "operator"
                       else "检测到 Mock 撕裂模信号超过预警阈值。")
    session.log(now, "磁体子 Agent", message or default_message, frame, incident, ai=ai)
    session.log(now, "等离子体 Agent", "已上报预警，保持当前工况并持续观察。", frame, incident, ai=ai)


def protect_from_tearing_mode(
    session: DemoRun, device, state: DeviceState, now: float, frame, incident: TearingModeEvent,
    *, message: str | None = None, ai: dict | None = None,
):
    incident.severity = "protection"
    session.tearing_mode = incident
    default_message = ("发现撕裂模异常信号（操作员注入）。" if incident.source == "operator"
                       else "Mock 撕裂模信号持续超过保护阈值。")
    session.log(now, "磁体子 Agent", message or default_message, frame, incident, ai=ai)
    state.pulse.shutdown_at = state.pulse.elapsed(now)
    state.pulse.ramp_down_seconds = PROTECTIVE_RAMP_SECONDS
    state.demo_fault = True
    state.record_change()
    session.fault_at = now
    protected = telemetry_device(device, state, now, frame["sampled_at"])
    session.log(now, "安全子 Agent", "触发模拟保护降功率，锁定后续脉冲。", protected, incident, ai=ai)
    session.log(now, "等离子体 Agent", "已进入保护降功率，持续跟踪温度、热储能与电功率。", protected, incident, ai=ai)
    return protected


def observe_mock_signal(session: DemoRun, device, state: DeviceState, now: float, frame):
    if frame["phase"] != "flat_top":
        session.mock_signal = 0.0
        session.mock_threshold_since = None
        return frame
    flat_top_seconds = frame["pulse"]["elapsed_seconds"] - RAMP_UP_SECONDS
    session.mock_signal = min(1.0, flat_top_seconds / MOCK_SIGNAL_RISE_SECONDS)
    deferred = session.ai_auto_defer and now < session.ai_auto_deadline
    if session.ai_auto_defer and not deferred:
        # The live worker did not refresh its lease in time; let the
        # deterministic Mock thresholds take over again.
        session.ai_auto_defer = False
    if session.mock_signal >= MOCK_WARNING_THRESHOLD and session.tearing_mode is None and not deferred:
        start_tearing_warning(session, frame, now, "agent")
    if session.mock_signal < MOCK_PROTECTION_THRESHOLD:
        session.mock_threshold_since = None
    elif session.mock_threshold_since is None:
        session.mock_threshold_since = now
    if deferred:
        return frame
    if (
        session.mock_signal >= MOCK_PROTECTION_THRESHOLD
        and session.mock_threshold_since is not None
        and now - session.mock_threshold_since >= MOCK_PROTECTION_DWELL_SECONDS
    ):
        return protect_from_tearing_mode(session, device, state, now, frame, session.tearing_mode)
    return frame


def collect(session: DemoRun, now: float, observe_mock: bool = True):
    readings = []
    sampled_at = utc_timestamp()
    for device, state in attached_devices():
        joined = state.demo_run_id != session.id
        if joined:
            connect_device(session, device, state, now)
        pulse = state.pulse
        if pulse and not state.demo_fault and now >= pulse.started + pulse.duration:
            # Keep cycle times on the simulation clock even if a browser is closed.
            cycles = max(1, int((now - pulse.started) // pulse.duration))
            state.demo_cycle += cycles - 1
            start_cycle(state, pulse.started + cycles * pulse.duration)
        frame = telemetry_device(device, state, now, sampled_at)
        if joined:
            session.log(now, "系统", f"{device['name']} 已加入演示，开始采集装置工况。", frame)
        if (
            observe_mock
            and session.scenario == "auto_tearing_mode"
            and device["id"] == FAULT_DEVICE
            and session.fault_at is None
        ):
            frame = observe_mock_signal(session, device, state, now, frame)
        incident = session.tearing_mode
        if incident and incident.device_id == device["id"] and incident.severity == "warning":
            expired = incident.warning_until is not None and now >= incident.warning_until
            if expired or frame["phase"] != "flat_top":
                session.log(now, "磁体子 Agent", "预警结束，恢复常规监测。", frame, incident)
                session.tearing_mode = None
        if state.demo_fault and not session.fault_output_logged and frame["phase"] in ("cooldown", "protected"):
            session.fault_output_logged = True
            session.log(now, "电力子 Agent", "装置毛电功率已降到零，保护锁定继续生效。", frame, incident)
        readings.append({
            "id": device["id"], "name": device["name"], "type_label": device["type_label"],
            "phase": frame["phase"], "sampled_at": frame["sampled_at"],
            "cycle": state.demo_cycle, "fault": state.demo_fault,
            "condition": frame["actual_inputs"],
            "gross_mwe": frame["outputs"]["gross_electric_mwe"],
            "aux_mwe": frame["outputs"]["auxiliary_mw"],
            "net_mwe": frame["outputs"]["net_electric_mwe"],
        })
    return readings


def frame_at(session: DemoRun, now: float, readings=None, observe_mock: bool = True):
    if readings is None:
        readings = collect(session, now, observe_mock=observe_mock) if session.active else []
    if session.active:
        session.sampled_at = now

    demand = session.demand_mw if session.active else 0.0
    gross = round(sum(device["gross_mwe"] for device in readings), 3)
    # 电网层只汇总数字孪生实时上报的净出力，不再依赖旧的六站能源 runtime。
    net = round(sum(device["net_mwe"] for device in readings), 3)
    gap = round(max(0.0, demand - net), 3)
    elapsed = session.sampled_at - session.started
    if session.active:
        if session.history and session.history[-1][0] == elapsed:
            session.history.pop()
        session.history.append((elapsed, net, demand))
        while elapsed - session.history[0][0] > HISTORY_SECONDS:
            session.history.popleft()

    incident = session.tearing_mode
    fault_device = next((device for device in readings if incident and device["id"] == incident.device_id), None)
    if session.active:
        risk = {
            "state": "monitoring",
            "device_id": None,
            "device_name": None,
            "event": None,
            "summary": "持续监测装置工况",
            "fault_time_seconds": session.fault_at - session.started if session.fault_at is not None else None,
        }
        if fault_device:
            label = "撕裂模预警，保持当前工况" if incident.severity == "warning" else "撕裂模保护降功率"
            risk.update(
                state=incident.severity, device_id=fault_device["id"], device_name=fault_device["name"],
                event="tearing_mode", event_id=incident.id, source=incident.source,
                summary=f"{fault_device['name']} · {label}",
            )
    else:
        risk = {
            "state": "standby",
            "device_id": None,
            "device_name": None,
            "event": None,
            "summary": "演示未启动",
            "fault_time_seconds": None,
        }
    session.latest = {
        "run_id": session.id, "active": session.active, "elapsed_seconds": elapsed,
        "scenario": session.scenario,
        "time_basis": "demo_seconds", "devices": readings,
        "grid": {
            "city": CITY_NAME,
            "virtual_grid_point": {
                "name": VIRTUAL_GRID_POINT, "supply_mw": net, "device_count": len(readings),
            },
            "demand_mw": demand, "gross_mwe": gross, "generation_mw": net,
            "net_basis": "digital_twin_net",
            "demand_mode": session.demand_mode,
            "shortfall_mw": gap,
            "history": list(session.history),
        },
        "risk": risk,
        "events": list(session.events),
    }
    return session.latest


def tick():
    with state_lock:
        if run and run.active:
            frame_at(run, monotonic())


def active_run(run_id: str):
    if run is None or not run.active or run.id != run_id:
        raise HTTPException(409, "这次演示已结束或已被替换。")
    return run


@router.get("")
def read_demo():
    with state_lock:
        if run and run.active:
            return run.latest
        return standby_summary()


@router.get("/supply")
def read_supply():
    """能源网络供电图数据：装置 → 虚拟并网点 → 单城市负荷。"""

    with state_lock:
        now = monotonic()
        if run and run.active:
            frame = run.latest or frame_at(run, now)
            return {
                "active": True,
                "run_id": frame["run_id"],
                "elapsed_seconds": frame["elapsed_seconds"],
                "city": {
                    "name": CITY_NAME,
                    "demand_mw": frame["grid"]["demand_mw"],
                    "shortfall_mw": frame["grid"]["shortfall_mw"],
                    "demand_mode": frame["grid"]["demand_mode"],
                },
                "virtual_grid_point": frame["grid"]["virtual_grid_point"],
                "devices": frame["devices"],
                "risk": frame["risk"],
            }
        devices = []
        sampled_at = utc_timestamp()
        for device, state in attached_devices():
            twin = telemetry_device(device, state, now, sampled_at)
            net = twin["outputs"]["net_electric_mwe"]
            devices.append({
                "id": device["id"], "name": device["name"], "type_label": device["type_label"],
                "phase": twin["phase"], "sampled_at": twin["sampled_at"], "cycle": state.demo_cycle,
                "fault": bool(twin.get("demo", {}).get("fault", False)),
                "gross_mwe": twin["outputs"]["gross_electric_mwe"],
                "aux_mwe": twin["outputs"]["auxiliary_mw"],
                "net_mwe": net,
            })
        return {
            "active": False,
            "run_id": None,
            "elapsed_seconds": None,
            "city": {"name": CITY_NAME, "demand_mw": None, "shortfall_mw": None, "demand_mode": None},
            "virtual_grid_point": {
                "name": VIRTUAL_GRID_POINT, "supply_mw": None,
                "device_count": len(devices),
            },
            "devices": devices,
            "risk": {"state": "standby", "summary": "演示未启动"},
        }


@router.post("/start")
def start_demo(settings: DemoStartSettings | None = None):
    global run
    with state_lock:
        now = monotonic()
        if run and run.active:
            return run.latest
        devices = attached_devices()
        if any(state.pulse and state.pulse.elapsed(now) < state.pulse.duration for _, state in devices):
            raise HTTPException(409, "有装置正在独立运行脉冲。请结束该脉冲并等冷却完成。")
        demand, mode = demand_value(settings, devices)
        session = DemoRun(uuid4().hex, now, demand, mode, now, scenario=getattr(settings, "scenario", "manual"))
        for device, state in devices:
            connect_device(session, device, state, now)
        run = session
        session.log(now, "系统", f"开始采集 {len(devices)} 台数字孪生装置的工况。")
        return frame_at(session, now)


@router.post("/{run_id}/demand")
def set_demand(run_id: str, settings: DemandSettings):
    with state_lock:
        session = active_run(run_id)
        now = monotonic()
        readings = collect(session, now)
        if settings.demand_mw is None:
            net = sum(device["net_mwe"] for device in readings)
            session.demand_mw = round(net * PRESET_DEMAND_FRACTION, 3)
            session.demand_mode = "preset"
        else:
            session.demand_mw = settings.demand_mw
            session.demand_mode = "manual"
        return frame_at(session, now, readings)


@router.post("/{run_id}/tearing-mode")
def inject_tearing_mode(
    run_id: str, device_id: str = FAULT_DEVICE, severity: TearingSeverity = "protection",
):
    with state_lock:
        session = active_run(run_id)
        now = monotonic()
        device = device_metadata(device_id)
        state = current_state(device)
        pulse = state.pulse
        if session.scenario != "manual":
            raise HTTPException(409, "当前演示由 Agent 自动检测撕裂模。")
        if session.fault_at is not None:
            raise HTTPException(409, "本轮已经注入过撕裂模事件。")
        if state.demo_run_id != run_id or pulse is None or pulse.phase(pulse.elapsed(now))[0] != "flat_top":
            raise HTTPException(409, "选择一台已进入平顶的演示托卡马克。")
        incident = session.tearing_mode
        if incident and incident.warning_until is not None and now < incident.warning_until and incident.device_id in DEVICES:
            if severity == "warning" or device_id != incident.device_id:
                raise HTTPException(409, "已有一条撕裂模预警，请等预警结束或升级同一装置的事件。")
        else:
            incident = None
        frame = telemetry_device(device, state, now, utc_timestamp())
        if severity == "warning":
            start_tearing_warning(session, frame, now, "operator")
        else:
            protect_from_tearing_mode(
                session, device, state, now, frame, incident or TearingModeEvent(device_id, "operator")
            )
        return frame_at(session, now)


@router.post("/{run_id}/stop")
def stop_demo(run_id: str):
    with state_lock:
        session = active_run(run_id)
        now = monotonic()
        frame_at(session, now)
        session.active = False
        for _, state in attached_devices():
            state.pulse = None
            state.demo_run_id = None
            state.demo_cycle = 0
            state.demo_fault = False
            state.record_change()
        clear_external_faults_locked()
        session.log(now, "系统", "结束本次演示，断开虚拟并网。")
        frame_at(session, now)
        return standby_summary()
