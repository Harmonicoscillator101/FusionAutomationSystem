"""Deterministic Mock analysis used in mock mode and on model fallback."""

from __future__ import annotations

from dataclasses import dataclass

from .. import demo
from .schemas import Decision, DeviceObservation, Handoff, Observation, SubAgentFinding


@dataclass
class MockResult:
    decision: Decision
    confidence: float
    reason: str
    handoff: Handoff
    findings: list[SubAgentFinding]


def _target(observation: Observation) -> DeviceObservation | None:
    return next((item for item in observation.devices if item.device_id == observation.target_device_id), None)


def _dwell(observation: Observation) -> float:
    if observation.elapsed_seconds is None or observation.mock_threshold_since_seconds is None:
        return 0.0
    return observation.elapsed_seconds - observation.mock_threshold_since_seconds


def _finding(
    observation: Observation, role: str, severity: Decision, confidence: float,
    evidence: list[str], recommendation: str,
) -> SubAgentFinding:
    return SubAgentFinding(
        role=role,  # type: ignore[arg-type]
        event_id=observation.event_id,
        device_id=observation.target_device_id,
        severity=severity,
        confidence=confidence,
        evidence=evidence,
        recommendation=recommendation,
    )


def analyze(observation: Observation) -> MockResult:
    """Produce a reproducible decision consistent with the Mock thresholds."""

    target = _target(observation)
    signal = observation.mock_tearing_signal
    dwell = _dwell(observation)
    grid = observation.grid
    phase = target.phase if target else "unknown"
    te = target.outputs.get("plasma_thermal_energy_mj") if target else None
    actual = target.condition if target else {}
    outputs = target.outputs if target else {}
    city_gap = grid.get("shortfall_mw") or 0.0
    storage = grid.get("storage") or {}
    storage_warning = observation.active and storage.get("status") in ("low", "empty")

    if observation.protection_used:
        decision: Decision = "observe"
        confidence = 0.96
        reason = "装置已处于保护降功率状态，本轮没有新的处置动作。"
    elif signal is not None and signal >= demo.MOCK_PROTECTION_THRESHOLD and dwell >= demo.MOCK_PROTECTION_DWELL_SECONDS:
        decision = "protect"
        confidence = 0.97
        reason = (
            f"Mock 撕裂模信号 {signal:.2f} 持续 {dwell:.1f} 演示秒超过保护阈值 "
            f"{demo.MOCK_PROTECTION_THRESHOLD:.2f}，需要保护降功率。"
        )
    elif signal is not None and signal >= demo.MOCK_WARNING_THRESHOLD:
        decision = "warn"
        confidence = 0.94
        reason = (
            f"Mock 撕裂模信号 {signal:.2f} 超过预警阈值 "
            f"{demo.MOCK_WARNING_THRESHOLD:.2f}，建议上报预警并继续观察。"
        )
    elif observation.incident is not None:
        decision = "observe"
        confidence = 0.90
        reason = "当前已有撕裂模事件，Mock 规则不重复触发，保持观察。"
    else:
        decision = "observe"
        confidence = 0.88
        reason = "当前 Mock 撕裂模信号未越限，系统保持观察。"
        if city_gap > 0.0005:
            reason += f" 城市供电缺口 {city_gap:.3f} MW，持续监测虚拟并网点净出力。"

    warning = signal is not None and signal >= demo.MOCK_WARNING_THRESHOLD
    magnet_evidence = []
    if signal is not None:
        magnet_evidence.append(f"Mock 撕裂模信号 {signal:.2f}（预警阈值 0.35，保护阈值 0.70）")
        magnet_evidence.append(f"超保护阈值持续时间 {dwell:.1f} 演示秒")
    if observation.incident is not None:
        magnet_evidence.append(
            f"当前事件 {observation.incident.event_id}：{observation.incident.severity}，来源 {observation.incident.source}",
        )
    if not magnet_evidence:
        magnet_evidence.append("当前没有撕裂模事件记录")

    plasma_evidence = [
        f"运行阶段 {phase}",
        f"Tₑ {actual.get('te', '—')} keV，Tᵢ {actual.get('ti', '—')} keV，nₑ {actual.get('ne', '—')} ×10¹⁹ m⁻³",
        f"聚变功率 {outputs.get('fusion_mw', '—')} MW，中子功率 {outputs.get('neutron_mw', '—')} MW",
    ]
    thermal_evidence = [
        f"等离子体热储能 {te if te is not None else '—'} MJ",
        "保护降功率期间需要跟踪热储能与温度回落" if decision == "protect" else "当前热参数处于监测范围",
    ]
    electrical_evidence = [
        f"装置毛电功率 {outputs.get('gross_electric_mwe', '—')} MWe，净电功率 {outputs.get('net_electric_mwe', '—')} MWe",
        f"城市需求 {grid.get('demand_mw', '—')} MW，并网点供电 {grid.get('supply_mw', '—')} MW，缺口 {city_gap:.3f} MW",
    ]
    if observation.active and storage:
        electrical_evidence.append(f"电力库存 {storage['soc']:.1%}，补供 {storage['discharge_mw']:.3f} MW")
    safety_evidence = [
        f"保护已触发：{'是' if observation.protection_used else '否'}",
        f"人工接管：{'是' if observation.takeover else '否'}",
        f"允许动作：{', '.join(observation.allowed_actions) or '无'}",
    ]

    if decision == "protect":
        plasma_severity: Decision = "protect"
        magnet_severity: Decision = "protect"
        thermal_severity: Decision = "warn"
        electrical_severity: Decision = "warn"
        safety_severity: Decision = "protect"
        thermal_recommendation = "保护降功率后持续跟踪温度与热储能回落，确认脉冲锁定。"
        electrical_recommendation = "向电网侧同步净出力下降，提示城市供电缺口变化。"
        safety_recommendation = "执行保护降功率并锁定后续脉冲，保留人工接管通道。"
        plasma_recommendation = "确认装置进入保护降功率并持续监测聚变功率。"
    elif decision == "warn":
        plasma_severity = "warn"
        magnet_severity = "warn"
        thermal_severity = "observe"
        electrical_severity = "observe"
        safety_severity = "warn"
        thermal_recommendation = "保持当前工况，继续观察热储能与温度趋势。"
        electrical_recommendation = "继续监测净出力；若预警升级，关注城市供电缺口。"
        safety_recommendation = "上报预警并保持工况，准备升级保护。"
        plasma_recommendation = "保持当前工况，等待磁体与安全子 Agent 的进一步判断。"
    else:
        plasma_severity = "observe"
        magnet_severity = "observe"
        thermal_severity = "observe"
        electrical_severity = "warn" if city_gap > 0.0005 else "observe"
        safety_severity = "observe"
        thermal_recommendation = "继续常规监测。"
        electrical_recommendation = "继续监测并网点净出力和城市缺口。"
        safety_recommendation = "保持观察；若出现新的事件信号，再由策略层评估。"
        plasma_recommendation = "保持当前工况，继续采样。"

    if storage_warning:
        electrical_severity = "warn"
        electrical_recommendation += " 电力库存不足，监测剩余补供能力。"

    findings = [
        _finding(observation, "plasma", plasma_severity, 0.90, plasma_evidence, plasma_recommendation),
        _finding(observation, "magnet", magnet_severity, 0.95, magnet_evidence,
                 "继续跟踪撕裂模信号及其持续时间。" if not warning else "按规则上报预警/保护，保留事件 ID。"),
        _finding(observation, "thermal", thermal_severity, 0.86, thermal_evidence, thermal_recommendation),
        _finding(observation, "electrical", electrical_severity, 0.88, electrical_evidence, electrical_recommendation),
        _finding(observation, "safety", safety_severity, 0.93, safety_evidence, safety_recommendation),
    ]
    return MockResult(
        decision=decision,
        confidence=confidence,
        reason=reason,
        handoff="human" if decision == "protect" else "safety",
        findings=findings,
    )
