"""Assign digital-twin telemetry to the agents responsible for each device."""

from functools import lru_cache
import json
from time import monotonic

from fastapi import APIRouter

from . import demo
from .digital_twin import (
    get_ready_device, current_state, state_lock, telemetry_device, telemetry_frames, utc_timestamp,
)
from .plasma import EQUILIBRIUM_FILES


router = APIRouter(prefix="/api/device-agents")


@lru_cache(maxsize=None)
def magnetic_reference(model: str):
    with EQUILIBRIUM_FILES[model].open(encoding="utf-8") as file:
        geometry = json.load(file)
    if model == "mast":
        return {"axis_toroidal_field_t": geometry["axisToroidalFieldT"], "plasma_current_ma": geometry["plasmaCurrentMA"]}
    if model == "w7x":
        low, high = geometry["axisToroidalFieldRangeT"]
        return {"axis_toroidal_field_min_t": low, "axis_toroidal_field_max_t": high, "field_periods": geometry["fieldPeriods"]}
    return {"axial_field_scale_t": geometry["axialFieldScaleT"], "plasma_current_ma": geometry["plasmaCurrentMA"]}


def monitor_device(frame, session):
    device = frame["device"]
    prefix = device["id"]
    parent_id = f"{prefix}:plasma"
    phase = frame["phase"]
    actual = frame["actual_inputs"]
    outputs = frame["outputs"]
    participation = frame.get("demo")
    affected = bool(participation and participation["fault"])
    held = frame.get("held", False)
    in_demo = bool(session and session.active and participation and participation["run_id"] == session.id)
    incident = session.tearing_mode if in_demo else None
    warning = bool(incident and incident.device_id == prefix and incident.severity == "warning")
    mock_target = in_demo and session.scenario == "auto_tearing_mode" and prefix == demo.FAULT_DEVICE
    magnet = magnetic_reference(device["model"]).copy()
    if device["type"] == "tokamak":
        magnet["tearing_mode_injected"] = warning or affected
    if mock_target:
        magnet["mock_tearing_signal"] = round(session.mock_signal, 3)
    electrical = {
        "gross_electric_mwe": outputs["gross_electric_mwe"],
        "net_electric_mwe": outputs["net_electric_mwe"],
        "electric_efficiency": outputs["electric_efficiency"],
    }
    if frame["pulse"]:
        electrical["pulse_gross_energy_mwh"] = frame["pulse"]["gross_energy_mwh"]
    risks = [dict(item) for item in frame.get("risks", [])]
    tearing = next((item for item in risks if item.get("risk_id") == "tearing_mode"), None)
    if tearing and (warning or affected):
        tearing["state"] = "protection" if affected else "warning"
        tearing["event_id"] = incident.id if incident else None
        tearing["evidence"] = ["全系统演示撕裂模事件"]

    def child(role, status, parameters):
        return {"id": f"{prefix}:{role}", "parent_id": parent_id, "role": role, "status": status,
                "parameters": parameters}

    children = [
        child("magnet", "fault_signal" if warning or affected else "reference", magnet),
        child("thermal", "tracking", {
            "electron_temperature_kev": actual["te"], "ion_temperature_kev": actual["ti"],
            "plasma_thermal_energy_mj": outputs["plasma_thermal_energy_mj"],
        }),
        child("electrical", "tracking", electrical),
        child("safety", "protecting" if affected or held else "monitoring", {
            "restart_locked": affected or held, "fault": "tearing_mode" if affected else None,
            "risk_summary": frame.get("risk_summary", {}),
        }),
    ]
    return {
        "device": device, "sampled_at": frame["sampled_at"], "revision": frame["revision"],
        "phase": phase, "run_id": participation["run_id"] if participation else None,
        "plasma": {
            "id": parent_id, "role": "plasma",
            "status": "protecting" if affected or held else "warning" if warning or frame["risk_summary"]["state"] == "warning" else "monitoring",
            "parameters": {
                "fuel": actual["fuel"], "electron_density_1e19_m3": actual["ne"],
                "fusion_mw": outputs["fusion_mw"], "neutron_mw": outputs["neutron_mw"],
            },
            "children": children,
        },
        "can_inject_tearing_mode": bool(
            in_demo and session.scenario == "manual" and phase == "flat_top" and session.fault_at is None
            and (incident is None or warning)
        ),
        "tearing_warning": warning,
        "risks": risks,
        "risk_summary": frame.get("risk_summary", {}),
    }


@router.get("")
def list_device_agents():
    with state_lock:
        now, sampled_at = monotonic(), utc_timestamp()
        session = demo.run
        return {
            "sampled_at": sampled_at,
            "run_id": session.id if session else None,
            "active": bool(session and session.active),
            "scenario": session.scenario if session and session.active else None,
            "decision_mode": session.decision_mode if session and session.active else None,
            "decision_fallback": session.ai_auto_fallback if session and session.active else None,
            "ai_takeover": bool(session and session.active and session.ai_takeover),
            "protection_used": bool(session and session.active and session.fault_at is not None),
            "devices": [monitor_device(frame, session) for frame in telemetry_frames(now, sampled_at)],
            "events": session.events.copy() if session else [],
        }


@router.get("/{device_id}")
def read_device_agent(device_id: str):
    with state_lock:
        device = get_ready_device(device_id)
        frame = telemetry_device(device, current_state(device), monotonic(), utc_timestamp())
        return monitor_device(frame, demo.run)


@router.post("/{device_id}/tearing-mode")
def inject_device_fault(device_id: str, run_id: str, severity: demo.TearingSeverity = "protection"):
    demo.inject_tearing_mode(run_id, device_id, severity)
    return list_device_agents()
