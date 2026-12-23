from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from os import environ
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from time import monotonic
from typing import Annotated, Any, Literal

import anyio
from fastapi import APIRouter, Body, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from .frc_pulse import FrcPulse
from .plasma import EQUILIBRIUM_FILES, STATIC, PlasmaInputs, PlasmaPoint, calculate_outputs, equilibrium_volumes
from .risks import definitions_for, evaluate_risks, summarize
from .tokamak_pulse import TokamakPulse, idle_state


router = APIRouter(prefix="/api/digital-twin")
DeviceType = Literal["tokamak", "stellarator", "frc"]
DEVICE_TYPES = {
    "tokamak": {"label": "托卡马克", "model": "mast", "description": "MAST 脉冲工况"},
    "stellarator": {"label": "仿星器", "model": "w7x", "description": "W7-X 稳态工况"},
    "frc": {"label": "场反位形", "model": "solovev", "description": "Solov’ev 稳态工况"},
}
PRESET = PlasmaInputs(fuel="dt", te=8, ti=15, ne=12)
REGISTRY_FILE = Path(environ.get("FAS_DEVICE_REGISTRY", Path(__file__).resolve().parents[1] / ".fas-devices.json"))
SAMPLE_INTERVAL_SECONDS = 0.5


class DeviceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: DeviceType
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)] | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)


def custom_device(device_id: str, registration: DeviceCreate):
    kind = DEVICE_TYPES[registration.type]
    return {
        "name": registration.name or f"{kind['label']} {device_id.rsplit('-', 1)[1]}",
        "type": registration.type,
        "type_label": kind["label"],
        "model": kind["model"],
        "description": kind["description"],
        "defaults": PlasmaInputs.model_validate(PRESET.model_dump() | registration.inputs).model_dump(),
    }


def load_registrations():
    try:
        with REGISTRY_FILE.open(encoding="utf-8") as file:
            return {key: DeviceCreate.model_validate(value) for key, value in json.load(file).items()}
    except FileNotFoundError:
        return {}


def save_registrations(registrations):
    REGISTRY_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=REGISTRY_FILE.parent, delete=False) as file:
            temporary = Path(file.name)
            json.dump({key: value.model_dump() for key, value in registrations.items()}, file, ensure_ascii=False, indent=2)
            file.write("\n")
        temporary.replace(REGISTRY_FILE)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)

DEVICES = {
    "tokamak-01": {
        "name": "托卡马克 01", "type": "tokamak", "type_label": "托卡马克",
        "model": "mast", "description": "D–T 基准演示工况",
        "defaults": {"fuel": "dt", "te": 8.0, "ti": 15.0, "ne": 12.0},
    },
    "tokamak-02": {
        "name": "托卡马克 02", "type": "tokamak", "type_label": "托卡马克",
        "model": "mast", "description": "D–³He 高离子温度演示工况",
        "defaults": {"fuel": "dhe3", "te": 10.0, "ti": 35.0, "ne": 15.0},
    },
    "stellarator-01": {
        "name": "仿星器 01", "type": "stellarator", "type_label": "仿星器",
        "model": "w7x", "description": "W7-X 五场周期 · D–T 演示工况",
        "defaults": {"fuel": "dt", "te": 8.0, "ti": 15.0, "ne": 12.0},
    },
    "frc-01": {
        "name": "场反位形 01", "type": "frc", "type_label": "场反位形",
        "model": "solovev", "description": "C-2W 尺度 · D–T 演示工况",
        "defaults": {"fuel": "dt", "te": 8.0, "ti": 15.0, "ne": 12.0},
    },
}
registrations = load_registrations()
DEVICES.update({key: custom_device(key, value) for key, value in registrations.items()})
issued_device_ids = set(DEVICES)


def utc_timestamp():
    return datetime.now(timezone.utc).isoformat()


@dataclass
class DeviceState:
    inputs: PlasmaInputs
    revision: int = 0
    updated_at: str = field(default_factory=utc_timestamp)
    pulse: TokamakPulse | None = None
    frc_pulse: FrcPulse | None = None
    frc_mode: Literal["steady", "pulse"] = "steady"
    held: bool = False
    active_risk: dict | None = None
    risk_crossings: dict[tuple[str, str], float] = field(default_factory=dict)
    demo_run_id: str | None = None
    demo_cycle: int = 0
    demo_fault: bool = False
    # 能源侧注入的“装置跳机”等外部故障：在 until 之前该装置对外表现为保护态、毛电为零
    external_fault: str | None = None
    external_fault_station: str | None = None
    external_fault_until: float = 0.0

    def record_change(self):
        self.revision += 1
        self.updated_at = utc_timestamp()


states: dict[str, DeviceState] = {}
state_lock = Lock()


def device_metadata(device_id):
    device = DEVICES.get(device_id)
    if device is None:
        raise HTTPException(404, "Unknown fusion device")
    path = f"/api/digital-twin/devices/{device_id}"
    equilibrium = EQUILIBRIUM_FILES.get(device["model"])
    return {
        "id": device_id, **{key: value for key, value in device.items() if key != "defaults"},
        "removable": device_id in registrations,
        "state_url": path, "stream_url": f"{path}/stream",
        "agent_url": f"/api/device-agents/{device_id}",
        "geometry_url": f"/static/{equilibrium.relative_to(STATIC).as_posix()}" if equilibrium else None,
    }


def get_ready_device(device_id):
    device = device_metadata(device_id)
    if device["model"] is None:
        raise HTTPException(409, "The device model is not available")
    return device


RECIRC_RATE_BY_TYPE = {"tokamak": 0.060, "stellarator": 0.050, "frc": 0.070}
RECIRC_PHASE_FACTOR = {
    "flat_top": 1.0, "steady": 1.0, "ramp_up": 1.7, "ramp_down": 1.4,
    "cooldown": 0.5, "complete": 0.0, "idle": 0.35, "protected": 0.0,
}


def snapshot(device, state: DeviceState, now: float):
    volumes = equilibrium_volumes(device["model"])
    external_active = state.external_fault is not None and now < state.external_fault_until
    if state.external_fault is not None and not external_active:
        state.external_fault = None
        state.external_fault_station = None
        state.external_fault_until = 0.0
    result = {
        "device": device,
        "revision": state.revision,
        "updated_at": state.updated_at,
        "inputs": state.inputs.model_dump(),
    }
    phase_for_aux = "steady"
    if device["type"] == "tokamak":
        outputs, pulse = state.pulse.observe(now, volumes) if state.pulse else idle_state(state.inputs.fuel, volumes)
        if state.demo_run_id:
            pulse.update(can_start=False, can_stop=False)
        result["pulse"] = pulse
        phase_for_aux = pulse.get("phase", "idle")
    elif device["type"] == "frc" and state.frc_mode == "pulse":
        outputs, frc_pulse = state.frc_pulse.observe(now, volumes) if state.frc_pulse else (
            calculate_outputs(PlasmaPoint(state.inputs.fuel, 1, 1, 0), volumes), None,
        )
        result["frc_pulse"] = frc_pulse
        phase_for_aux = frc_pulse["phase"] if frc_pulse else "idle"
    else:
        outputs = calculate_outputs(state.inputs, volumes)
    if device["type"] == "frc":
        result["frc_mode"] = state.frc_mode
    risk_phase = phase_for_aux
    if state.held and phase_for_aux == "steady":
        outputs = {**outputs, "gross_electric_mwe": 0.0, "electric_efficiency": 0.0}
        phase_for_aux = "protected"
    if external_active:
        # 外部故障期间装置不出力：只把电功率相关字段压到 0，聚变功率等仍保留供回放核对
        outputs = dict(outputs)
        outputs["gross_electric_mwe"] = 0.0
        outputs["electric_efficiency"] = 0.0
        result["energy_fault"] = {
            "reason": state.external_fault,
            "station_id": state.external_fault_station,
            "remaining_seconds": round(max(0.0, state.external_fault_until - now), 1),
        }
    # 装置自报“能量输入接口”：回环/厂用电随堆型与运行阶段变化，能源侧直接消费这个字段
    recirc_fraction = RECIRC_RATE_BY_TYPE.get(device["type"], 0.050) * RECIRC_PHASE_FACTOR.get(phase_for_aux, 1.0)
    recirc_fraction = min(max(recirc_fraction, 0.0), 0.5)
    auxiliary_mw = round(outputs["gross_electric_mwe"] * recirc_fraction, 4)
    outputs = dict(outputs)
    outputs["auxiliary_mw"] = auxiliary_mw
    outputs["net_electric_mwe"] = round(outputs["gross_electric_mwe"] - auxiliary_mw, 4)
    outputs["recirc_fraction"] = round(recirc_fraction, 4)
    result["outputs"] = outputs
    actual = (result.get("pulse") or result.get("frc_pulse") or {}).get("actual_inputs", result["inputs"])
    result.update(phase=phase_for_aux, actual_inputs=actual, held=state.held, instability=state.active_risk)
    result["risks"] = evaluate_risks({**result, "phase": risk_phase})
    for risk in result["risks"]:
        since = state.risk_crossings.get((risk["risk_id"], risk["state"]))
        if since is not None:
            risk["duration_seconds"] = round(max(0, now - since), 2)
        incident = state.active_risk
        if incident and risk["risk_id"] == incident["risk_id"]:
            risk["event_id"] = incident["event_id"]
            risk["protection_locked"] = state.held and incident["state"] == "protection"
            injected = incident.get("injected_signal")
            if injected:
                risk["injected_signal"] = {
                    **injected, "duration_seconds": round(max(0, now - injected["started"]), 2),
                }
    result["risk_summary"] = summarize(result["risks"])
    if state.demo_run_id or external_active:
        result["demo"] = {
            "run_id": state.demo_run_id,
            "cycle": state.demo_cycle,
            "fault": bool(state.demo_fault or external_active),
        }
    return result


def set_external_fault(device_id: str, reason: str, until: float, station_id: str | None = None) -> None:
    """给装置打一个外部（能源侧）故障标记，直到 ``until`` 之前毛电为零。"""

    with state_lock:
        device = get_ready_device(device_id)
        state = current_state(device)
        state.external_fault = reason
        state.external_fault_station = station_id
        state.external_fault_until = until
        state.record_change()


def clear_external_faults_locked() -> int:
    """清掉所有外部故障标记；调用方必须已持有 ``state_lock``。"""

    cleared = 0
    for device_id in DEVICES:
        state = states.get(device_id)
        if state is not None and state.external_fault is not None:
            state.external_fault = None
            state.external_fault_station = None
            state.external_fault_until = 0.0
            state.record_change()
            cleared += 1
    return cleared


def clear_external_faults() -> int:
    """清掉所有外部故障标记，返回被清掉的装置数。"""

    with state_lock:
        return clear_external_faults_locked()


def reset_device_states() -> tuple[dict[str, dict], list[str]]:
    """把全部装置复位到出厂默认参数并停止/清除脉冲状态机与外部故障。

    只改输入参数不够：托卡马克 `state.pulse` 仍是爬升中的对象时，
    即便参数回默认值，下一次 snapshot 仍会沿旧脉冲继续爬升。
    这里在同一把锁内把 pulse 置空、清外部故障、恢复默认输入，返回
    (各装置复位后的 inputs/gross_mw, 被停止脉冲的装置 id 列表)。
    """

    restored: dict[str, dict] = {}
    stopped: list[str] = []
    now = monotonic()
    with state_lock:
        for device_id, meta in DEVICES.items():
            defaults = meta.get("defaults")
            if not defaults or meta.get("model") is None:
                continue
            state = states.get(device_id)
            if state is None:
                state = DeviceState(PlasmaInputs(**defaults))
                states[device_id] = state
            else:
                if state.pulse is not None:
                    stopped.append(device_id)
                state.inputs = PlasmaInputs(**defaults)
                state.pulse = None
                state.frc_pulse = None
                state.frc_mode = "steady"
                state.held = False
                state.active_risk = None
                state.risk_crossings.clear()
                state.external_fault = None
                state.external_fault_station = None
                state.external_fault_until = 0.0
                state.demo_fault = False
                state.record_change()
            device = device_metadata(device_id)
            snap = snapshot(device, state, now)
            restored[device_id] = {
                "inputs": snap["inputs"],
                "gross_mw": round(snap["outputs"]["gross_electric_mwe"], 4),
            }
    return restored, stopped


def current_state(device):
    device_id = device["id"]
    if device_id not in states:
        defaults = PlasmaInputs(**DEVICES[device_id]["defaults"])
        states[device_id] = DeviceState(defaults)
    return states[device_id]


@router.get("/device-types")
def device_types():
    parameters = PlasmaInputs.model_json_schema()["properties"]
    return [
        {"type": device_type, **kind, "defaults": PRESET.model_dump(),
         "parameters": parameters}
        for device_type, kind in DEVICE_TYPES.items()
    ]


@router.get("/devices")
def list_devices():
    with state_lock:
        return [device_metadata(device_id) for device_id in DEVICES]


def input_validation_error(error: ValidationError, *path: str):
    return RequestValidationError([
        {**issue, "loc": ("body", *path, *issue["loc"])}
        for issue in error.errors(include_context=False, include_input=False, include_url=False)
    ])


@router.post("/devices", status_code=201)
def create_device(registration: DeviceCreate):
    with state_lock:
        sequence = 1
        while (device_id := f"{registration.type}-{sequence:02d}") in issued_device_ids or device_id in DEVICES:
            sequence += 1
        try:
            device = custom_device(device_id, registration)
        except ValidationError as error:
            raise input_validation_error(error, "inputs") from error
        registration = registration.model_copy(update={"inputs": device["defaults"]})
        try:
            save_registrations(registrations | {device_id: registration})
        except OSError as error:
            raise HTTPException(503, "Could not save the device registry") from error
        registrations[device_id] = registration
        DEVICES[device_id] = device
        issued_device_ids.add(device_id)
        metadata = device_metadata(device_id)
        return snapshot(metadata, current_state(metadata), monotonic())


@router.delete("/devices/{device_id}", status_code=204)
def delete_device(device_id: str):
    with state_lock:
        if device_id not in DEVICES:
            raise HTTPException(404, "Unknown fusion device")
        if device_id not in registrations:
            raise HTTPException(409, "Built-in fusion devices cannot be removed")
        remaining = registrations.copy()
        del remaining[device_id]
        try:
            save_registrations(remaining)
        except OSError as error:
            raise HTTPException(503, "Could not save the device registry") from error
        del registrations[device_id]
        del DEVICES[device_id]
        states.pop(device_id, None)
    return Response(status_code=204)


def telemetry_device(device, state: DeviceState, now: float, sampled_at: str):
    frame = snapshot(device, state, now)
    pulse = frame.pop("pulse", None)
    phase = frame["phase"]
    if frame.get("energy_fault"):
        phase = "protected"
    return {
        **frame,
        "sampled_at": sampled_at,
        "time_basis": "demo_seconds",
        "phase": "protected" if state.demo_fault and phase == "complete" else phase,
        "pulse": {key: value for key, value in pulse.items() if key != "power_history"} if pulse else None,
    }


def telemetry_frames(now: float, sampled_at: str):
    for key in DEVICES:
        if DEVICES[key]["model"] is not None:
            device = device_metadata(key)
            yield telemetry_device(device, current_state(device), now, sampled_at)


def sample_telemetry(device_id: str | None):
    with state_lock:
        now, sampled_at = monotonic(), utc_timestamp()
        if device_id is not None:
            device = get_ready_device(device_id)
            return telemetry_device(device, current_state(device), now, sampled_at)
        return {"sampled_at": sampled_at, "time_basis": "demo_seconds", "devices": list(telemetry_frames(now, sampled_at))}


def telemetry_stream(request: Request, device_id: str | None):
    async def events():
        while not await request.is_disconnected():
            try:
                frame = await anyio.to_thread.run_sync(sample_telemetry, device_id)
            except HTTPException as error:
                if error.status_code != 404:
                    raise
                yield "event: device-removed\ndata: {}\n\n"
                return
            yield "event: telemetry\ndata: " + json.dumps(frame, ensure_ascii=False) + "\n\n"
            await anyio.sleep(SAMPLE_INTERVAL_SECONDS)

    return StreamingResponse(
        events(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/telemetry")
def read_telemetry():
    return sample_telemetry(None)


@router.get("/telemetry/stream")
async def stream_telemetry(request: Request):
    return telemetry_stream(request, None)


@router.get("/risk-definitions")
def read_risk_definitions(device_type: DeviceType | None = None):
    return {"threshold_class": "demo", "risks": definitions_for(device_type)}


@router.get("/devices/{device_id}/risks")
def read_device_risks(device_id: str):
    with state_lock:
        device = get_ready_device(device_id)
        frame = telemetry_device(device, current_state(device), monotonic(), utc_timestamp())
        return {"device_id": device_id, "sampled_at": frame["sampled_at"], "summary": frame["risk_summary"], "risks": frame["risks"]}


@router.get("/devices/{device_id}")
def read_state(device_id: str):
    with state_lock:
        device = get_ready_device(device_id)
        return snapshot(device, current_state(device), monotonic())


@router.get("/devices/{device_id}/stream")
async def stream_device(device_id: str, request: Request):
    with state_lock:
        get_ready_device(device_id)
    return telemetry_stream(request, device_id)


@router.patch("/devices/{device_id}/inputs")
def update_inputs(device_id: str, changes: Annotated[dict[str, Any], Body(min_length=1)]):
    with state_lock:
        device = get_ready_device(device_id)
        state = current_state(device)
        try:
            inputs = PlasmaInputs.model_validate(state.inputs.model_dump() | changes)
        except ValidationError as error:
            raise input_validation_error(error) from error
        now = monotonic()
        if state.pulse:
            elapsed = state.pulse.elapsed(now)
            if elapsed < state.pulse.plasma_end and inputs.fuel != state.inputs.fuel:
                raise HTTPException(409, "Fuel can be changed after the plasma pulse ends")
            if elapsed < state.pulse.shutdown_at and inputs != state.inputs:
                state.pulse.retarget(elapsed, inputs)
        state.inputs = inputs
        state.record_change()
        return snapshot(device, state, now)


@router.post("/devices/{device_id}/pulse/{action}")
def command_pulse(device_id: str, action: Literal["start", "stop"]):
    with state_lock:
        device = get_ready_device(device_id)
        if device["type"] != "tokamak":
            raise HTTPException(409, "Pulse control is available for tokamak devices")
        state = current_state(device)
        if state.demo_run_id:
            raise HTTPException(409, "The system demo controls this device's pulse")
        now = monotonic()
        pulse = state.pulse
        elapsed = pulse.elapsed(now) if pulse else 0.0
        if action == "start":
            if pulse and elapsed < pulse.duration:
                raise HTTPException(409, "The pulse or cooldown is in progress")
            state.pulse = TokamakPulse.start(now, state.inputs)
        else:
            if pulse is None or elapsed >= pulse.shutdown_at:
                raise HTTPException(409, "The device is not ramping up or in flat top")
            pulse.shutdown_at = elapsed
        state.record_change()
        return snapshot(device, state, now)
