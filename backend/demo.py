"""Shared device demonstration and a site-level power summary."""

from collections import deque
from dataclasses import dataclass, field
from time import monotonic
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .digital_twin import (
    DEVICES, SAMPLE_INTERVAL_SECONDS, DeviceState, clear_external_faults_locked, current_state,
    device_metadata, state_lock, telemetry_device, utc_timestamp,
)
from .plasma import calculate_outputs, equilibrium_volumes
from .tokamak_pulse import TokamakPulse


router = APIRouter(prefix="/api/demo")
FAULT_DEVICE = "tokamak-01"
STATION_NET_FRACTION = 0.9
PRESET_DEMAND_FRACTION = 0.95
PROTECTIVE_RAMP_SECONDS = 3
TICK_SECONDS = SAMPLE_INTERVAL_SECONDS
HISTORY_SECONDS = 90


class DemandSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    demand_mw: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None


@dataclass
class DemoRun:
    id: str
    started: float
    demand_mw: float
    demand_mode: Literal["preset", "manual"]
    sampled_at: float
    active: bool = True
    fault_at: float | None = None
    fault_device_id: str | None = None
    fault_output_logged: bool = False
    events: list[dict] = field(default_factory=list)
    history: deque[tuple[float, float, float]] = field(default_factory=lambda: deque(maxlen=200))
    latest: dict = field(default_factory=dict)

    def log(self, now: float, actor: str, event: str, frame: dict | None = None):
        self.events.append({
            "time_seconds": now - self.started, "actor": actor, "event": event,
            "device_id": frame["device"]["id"] if frame else None,
            "snapshot": {
                "phase": frame["phase"], "revision": frame["revision"],
                "actual_inputs": frame["actual_inputs"],
                "gross_electric_mwe": frame["outputs"]["gross_electric_mwe"],
                "restart_locked": frame.get("demo", {}).get("fault", False),
            } if frame else None,
        })


run: DemoRun | None = None


def attached_devices():
    devices = [device_metadata(device_id) for device_id in DEVICES]
    return [(device, current_state(device)) for device in devices]


def energy_net_mw(gross: float) -> tuple[float, str]:
    """净出力优先取能源侧十站并网净出力，取不到时退回旧的 0.90 估算。

    能源侧已经扣掉装置回环功率与各站输配折算，首页若继续用“毛电 × 0.9”
    会与 /energy 的数字对不上（同一时刻两页两个净出力）。
    """

    try:
        from .energy import runtime as energy_runtime

        balance = energy_runtime.snapshot()
        stations = balance.get("stations") or []
        if stations:
            return round(sum(item["net_mw"] for item in stations), 3), "energy"
    except Exception:  # 能源侧尚未初始化或不可用时保持旧行为，不能拖垮首页
        pass
    return STATION_NET_FRACTION * gross, "estimate"


def preset_demand(devices):
    gross = sum(
        calculate_outputs(state.inputs, equilibrium_volumes(device["model"]))["gross_electric_mwe"]
        for device, state in devices
    )
    net, _ = energy_net_mw(gross)
    return net * PRESET_DEMAND_FRACTION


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


def collect(session: DemoRun, now: float):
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
        if state.demo_fault and not session.fault_output_logged and frame["phase"] in ("cooldown", "protected"):
            session.fault_output_logged = True
            session.log(now, "电力子 Agent", "装置毛电功率已降到零，保护锁定继续生效。", frame)
        readings.append({
            "id": device["id"], "name": device["name"], "type_label": device["type_label"],
            "phase": frame["phase"], "sampled_at": frame["sampled_at"],
            "cycle": state.demo_cycle, "fault": state.demo_fault,
            "condition": frame["actual_inputs"],
            "gross_mwe": frame["outputs"]["gross_electric_mwe"],
        })
    return readings


def frame_at(session: DemoRun, now: float, readings=None):
    if readings is None:
        readings = collect(session, now) if session.active else []
    if session.active:
        session.sampled_at = now

    demand = session.demand_mw if session.active else 0.0
    gross = sum(device["gross_mwe"] for device in readings)
    net, basis = energy_net_mw(gross)
    gap = max(0.0, demand - net)
    elapsed = session.sampled_at - session.started
    if session.active:
        if session.history and session.history[-1][0] == elapsed:
            session.history.pop()
        session.history.append((elapsed, net, demand))
        while elapsed - session.history[0][0] > HISTORY_SECONDS:
            session.history.popleft()

    session.latest = {
        "run_id": session.id, "active": session.active, "elapsed_seconds": elapsed,
        "time_basis": "demo_seconds", "devices": readings,
        "grid": {
            "demand_mw": demand, "gross_mwe": gross, "generation_mw": net,
            "net_basis": basis,
            "demand_mode": session.demand_mode,
            "shortfall_mw": gap,
            "history": list(session.history),
        },
        "risk": {
            "state": "protection" if session.fault_at is not None else "monitoring",
            "device_id": session.fault_device_id,
            "fault_time_seconds": session.fault_at - session.started if session.fault_at is not None else None,
        },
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


@router.post("/start")
def start_demo(settings: DemandSettings | None = None):
    global run
    with state_lock:
        now = monotonic()
        if run and run.active:
            return run.latest
        devices = attached_devices()
        if any(state.pulse and state.pulse.elapsed(now) < state.pulse.duration for _, state in devices):
            raise HTTPException(409, "有装置正在独立运行脉冲。请结束该脉冲并等冷却完成。")
        demand, mode = demand_value(settings, devices)
        session = DemoRun(uuid4().hex, now, demand, mode, now)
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
            gross = sum(device["gross_mwe"] for device in readings)
            net, _ = energy_net_mw(gross)
            session.demand_mw = net * PRESET_DEMAND_FRACTION
            session.demand_mode = "preset"
        else:
            session.demand_mw = settings.demand_mw
            session.demand_mode = "manual"
        return frame_at(session, now, readings)


@router.post("/{run_id}/tearing-mode")
def inject_tearing_mode(run_id: str, device_id: str = FAULT_DEVICE):
    with state_lock:
        session = active_run(run_id)
        now = monotonic()
        device = device_metadata(device_id)
        state = current_state(device)
        pulse = state.pulse
        if session.fault_at is not None:
            raise HTTPException(409, "本轮已经注入过撕裂模事件。")
        if state.demo_run_id != run_id or pulse is None or pulse.phase(pulse.elapsed(now))[0] != "flat_top":
            raise HTTPException(409, "选择一台已进入平顶的演示托卡马克。")
        session.log(now, "磁体子 Agent", "收到撕裂模演示信号。", telemetry_device(device, state, now, utc_timestamp()))
        pulse.shutdown_at = pulse.elapsed(now)
        pulse.ramp_down_seconds = PROTECTIVE_RAMP_SECONDS
        state.demo_fault = True
        state.record_change()
        session.fault_at = now
        session.fault_device_id = device_id
        protected = telemetry_device(device, state, now, utc_timestamp())
        session.log(now, "安全子 Agent", "触发模拟保护降功率，锁定后续脉冲。", protected)
        session.log(now, "等离子体 Agent", "已进入保护降功率，持续跟踪温度、热储能与电功率。", protected)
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
        # 全系统演示结束：能源侧的注入扰动与装置外部故障一并撤销，避免演示停止后仍有事件在跑
        try:
            from .energy import runtime as energy_runtime

            energy_runtime.clear_events()
        except Exception:
            pass
        clear_external_faults_locked()
        session.log(now, "系统", "结束本次演示，断开虚拟并网。")
        frame_at(session, now)
        return standby_summary()
