"""Deterministic device-risk calculations and threshold definitions."""

from __future__ import annotations

from typing import Any


RISK_RANK = {"protection": 4, "warning": 3, "watch": 2, "unknown": 1, "normal": 0}


RISK_DEFINITIONS: list[dict[str, Any]] = [
    {"risk_id": "tearing_mode", "label": "撕裂模不稳定性", "device_types": ["tokamak"], "signal": "tearing_signal", "unit": "normalized", "threshold_class": "demo", "threshold": {"watch": 0.25, "warning": 0.35, "protection": 0.70, "clear": 0.20}, "dwell_seconds": 1.0, "allowed_actions": ["observe", "warn", "protect"]},
    {"risk_id": "density_limit", "label": "密度极限", "device_types": ["tokamak", "stellarator", "frc"], "signal": "ne_over_limit", "unit": "normalized", "threshold_class": "demo", "threshold": {"watch": 0.70, "warning": 0.85, "protection": 1.00, "clear": 0.75}, "dwell_seconds": 1.0, "allowed_actions": ["observe", "warn", "ramp_down", "protect"]},
    {"risk_id": "beta_pressure_limit", "label": "等离子体压力极限", "device_types": ["tokamak", "stellarator", "frc"], "signal": "pressure_ratio", "unit": "normalized", "threshold_class": "demo", "threshold": {"watch": 0.70, "warning": 0.85, "protection": 1.00, "clear": 0.75}, "dwell_seconds": 1.0, "allowed_actions": ["observe", "warn", "ramp_down", "protect"]},
    {"risk_id": "thermal_overload", "label": "热负荷超限", "device_types": ["tokamak", "stellarator", "frc"], "signal": "thermal_ratio", "unit": "normalized", "threshold_class": "demo", "threshold": {"watch": 0.70, "warning": 0.85, "protection": 1.00, "clear": 0.75}, "dwell_seconds": 2.0, "allowed_actions": ["observe", "warn", "ramp_down", "protect"]},
    {"risk_id": "magnet_quench_margin", "label": "磁体失超裕度", "device_types": ["tokamak", "stellarator", "frc"], "signal": "quench_load", "unit": "normalized", "threshold_class": "demo", "threshold": {"watch": 0.30, "warning": 0.15, "protection": 0.05, "clear": 0.25}, "dwell_seconds": 1.0, "allowed_actions": ["observe", "warn", "protect"]},
    {"risk_id": "wall_heat_flux", "label": "第一壁热流密度", "device_types": ["tokamak", "stellarator"], "signal": "wall_heat_flux_ratio", "unit": "normalized", "threshold_class": "demo", "threshold": {"watch": 0.70, "warning": 0.85, "protection": 1.00, "clear": 0.75}, "dwell_seconds": 2.0, "allowed_actions": ["observe", "warn", "ramp_down"]},
    {"risk_id": "vacuum_abnormal", "label": "真空异常", "device_types": ["tokamak", "stellarator", "frc"], "signal": "vacuum_pressure_ratio", "unit": "normalized", "threshold_class": "demo", "threshold": {"watch": 0.70, "warning": 0.85, "protection": 1.00, "clear": 0.75}, "dwell_seconds": 1.0, "allowed_actions": ["observe", "warn", "protect"]},
    {"risk_id": "vertical_displacement", "label": "垂直位移控制裕度", "device_types": ["tokamak"], "signal": "vertical_displacement_ratio", "unit": "normalized", "threshold_class": "demo", "threshold": {"watch": 0.70, "warning": 0.85, "protection": 1.00, "clear": 0.75}, "dwell_seconds": 1.0, "allowed_actions": ["observe", "warn", "protect"]},
    {"risk_id": "island_error", "label": "磁岛误差", "device_types": ["stellarator"], "signal": "island_error_ratio", "unit": "normalized", "threshold_class": "demo", "threshold": {"watch": 0.70, "warning": 0.85, "protection": 1.00, "clear": 0.75}, "dwell_seconds": 1.0, "allowed_actions": ["observe", "warn", "ramp_down"]},
    {"risk_id": "translation_tilt", "label": "平移与倾斜失稳", "device_types": ["frc"], "signal": "translation_tilt_ratio", "unit": "normalized", "threshold_class": "demo", "threshold": {"watch": 0.70, "warning": 0.85, "protection": 1.00, "clear": 0.75}, "dwell_seconds": 1.0, "allowed_actions": ["observe", "warn", "protect"]},
    {"risk_id": "confinement_loss", "label": "约束性能下降", "device_types": ["frc"], "signal": "confinement_loss_ratio", "unit": "normalized", "threshold_class": "demo", "threshold": {"watch": 0.70, "warning": 0.85, "protection": 1.00, "clear": 0.75}, "dwell_seconds": 2.0, "allowed_actions": ["observe", "warn", "protect"]},
]


def definitions_for(device_type: str | None = None) -> list[dict[str, Any]]:
    return [dict(item) for item in RISK_DEFINITIONS if device_type is None or device_type in item["device_types"]]


def crossed_threshold(risk, level):
    value = risk["value"]
    if value is None:
        return False
    limit = risk["threshold"][level]
    return value <= limit if risk["risk_id"] == "magnet_quench_margin" else value >= limit


def risk_state(risk):
    if risk["value"] is None:
        return "unknown"
    for level in ("protection", "warning", "watch"):
        if crossed_threshold(risk, level):
            return level
    return "normal"


def _ratio_signals(device_type: str, actual: dict[str, Any], outputs: dict[str, Any], phase: str) -> dict[str, float | None]:
    ne, te, ti = float(actual.get("ne") or 0.0), float(actual.get("te") or 0.0), float(actual.get("ti") or 0.0)
    thermal, fusion = float(outputs.get("plasma_thermal_energy_mj") or 0.0), float(outputs.get("fusion_mw") or 0.0)
    density_limit = {"tokamak": 18.0, "stellarator": 16.0, "frc": 20.0}[device_type]
    pressure_limit = {"tokamak": 800.0, "stellarator": 720.0, "frc": 520.0}[device_type]
    thermal_limit = {"tokamak": 320.0, "stellarator": 260.0, "frc": 80.0}[device_type]
    wall_limit = {"tokamak": 260.0, "stellarator": 180.0}.get(device_type)
    active_factor = 1.0 if phase in {"flat_top", "steady"} else 0.65
    signals: dict[str, float | None] = {
        "ne_over_limit": ne / density_limit,
        "pressure_ratio": ne * (te + ti) / pressure_limit,
        "thermal_ratio": max(te / 35.0, ti / 65.0, thermal / thermal_limit),
        "quench_load": min(0.96, 0.22 + ne / (density_limit * 5.0) + (0.10 if phase == "ramp_up" else 0.0)),
        "wall_heat_flux_ratio": None if wall_limit is None else fusion / wall_limit * active_factor,
        "vacuum_pressure_ratio": 0.18 + (0.12 if phase in {"ramp_up", "ramp_down"} else 0.0),
        "vertical_displacement_ratio": 0.18 + (0.08 if phase == "ramp_up" else 0.0),
        "island_error_ratio": 0.18 + ne / 100.0 if device_type == "stellarator" else None,
        "translation_tilt_ratio": 0.20 + ti / 100.0 if device_type == "frc" else None,
        "confinement_loss_ratio": 0.20 + (0.20 if phase in {"ramp_down", "cooldown"} else 0.0) if device_type == "frc" else None,
    }
    return {key: (round(value, 4) if value is not None else None) for key, value in signals.items()}


def evaluate_risks(frame: dict[str, Any], tearing_signal: float | None = None) -> list[dict[str, Any]]:
    device, actual, outputs = frame["device"], frame.get("actual_inputs") or frame.get("inputs") or {}, frame.get("outputs") or {}
    signals = _ratio_signals(device["type"], actual, outputs, frame.get("phase", "unknown"))
    signals["tearing_signal"] = 0.0 if tearing_signal is None else tearing_signal
    result = []
    for definition in definitions_for(device["type"]):
        value = signals.get(definition["signal"])
        risk = {**definition, "value": value}
        result.append({
            **risk, "state": risk_state(risk), "duration_seconds": 0.0, "trend": None,
            "evidence": [] if value is None else [f"{definition['signal']}={value:g}"],
            "source": "derived", "event_id": None,
        })
    return result


def summarize(risks: list[dict[str, Any]]) -> dict[str, Any]:
    highest = max(risks, key=lambda item: (
        RISK_RANK[effective_risk_state(item)], bool(item.get("protection_locked")),
    ), default=None)
    return {
        "state": effective_risk_state(highest) if highest else "unknown",
        "signal_state": highest["state"] if highest else "unknown",
        "protection_locked": bool(highest and highest.get("protection_locked")),
        "highest_risk_id": highest["risk_id"] if highest else None,
        "highest_risk_label": highest["label"] if highest else None,
        "active_count": sum(RISK_RANK[effective_risk_state(item)] >= RISK_RANK["watch"] for item in risks),
        "risk_count": len(risks),
    }


def effective_risk_state(risk):
    if risk.get("protection_locked"):
        return "protection"
    injected = risk.get("injected_signal")
    if injected and RISK_RANK[injected["state"]] > RISK_RANK[risk["state"]]:
        return injected["state"]
    return risk["state"]
