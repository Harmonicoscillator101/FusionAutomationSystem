"""Deterministic policy layer between model advice and the digital twin.

The model may only propose ``observe``, ``warn`` or ``protect``.  This module
re-checks the live demonstration state under the digital-twin lock and is the
only place that turns a real-Agent decision into a tearing-mode event.
"""

from __future__ import annotations

from time import monotonic
from typing import Any

from fastapi import HTTPException

from .. import demo, digital_twin
from .config import AIConfig
from .schemas import Decision, Observation, PolicyResult


SEVERITY_RANK: dict[str, int] = {"observe": 0, "warn": 1, "protect": 2}
DECISION_LABELS: dict[str, str] = {"observe": "观察", "warn": "预警", "protect": "保护"}
ACTION_BY_DECISION: dict[str, str] = {
    "observe": "none",
    "warn": "trigger_tearing_warning",
    "protect": "trigger_tearing_protection",
}


def auto_required_decision(observation: Observation) -> Decision | None:
    """Return the deterministic safety requirement for the automatic demo.

    The Mock scenario is a scripted demonstration.  The real Agent still
    observes and reasons, but the policy guard ensures the graded thresholds
    are respected even if the model under- or over-reacts.
    """

    if observation.scenario != "auto_tearing_mode":
        return None
    if observation.protection_used:
        return "observe"
    signal = observation.mock_tearing_signal
    if signal is None:
        return None
    if signal >= demo.MOCK_WARNING_THRESHOLD:
        if signal >= demo.MOCK_PROTECTION_THRESHOLD:
            dwell = 0.0
            if observation.elapsed_seconds is not None and observation.mock_threshold_since_seconds is not None:
                dwell = observation.elapsed_seconds - observation.mock_threshold_since_seconds
            if dwell >= demo.MOCK_PROTECTION_DWELL_SECONDS:
                return "protect"
        return "warn"
    return "observe"


def _incident_view(incident: demo.TearingModeEvent | None) -> dict[str, Any] | None:
    if incident is None:
        return None
    return {
        "event_id": incident.id,
        "device_id": incident.device_id,
        "severity": incident.severity,
        "source": incident.source,
    }


def _deny(action: str, event_id: str, device_id: str | None, message: str) -> PolicyResult:
    return PolicyResult(
        allowed=False, action=action, status="denied", message=message,
        event_id=event_id, device_id=device_id,
    )


def _policy_message(metadata: dict | None, key: str, fallback: str) -> str | None:
    if (metadata or {}).get("source") != "model":
        return None
    return fallback


def apply_decision(
    observation: Observation,
    *,
    decision: Decision,
    confidence: float,
    reason: str,
    config: AIConfig,
    apply: bool = True,
    metadata: dict | None = None,
) -> PolicyResult:
    """Validate and, when allowed, apply a model decision.

    All checks and mutations happen while holding ``digital_twin.state_lock``.
    The model is never allowed to write device inputs directly.
    """

    event_id = observation.event_id
    action = ACTION_BY_DECISION[decision]
    device_id = observation.target_device_id
    if decision == "observe":
        return PolicyResult(
            allowed=True, action="none", status="skipped",
            message="建议继续观察，不需要处置。", event_id=event_id, device_id=device_id,
        )

    with digital_twin.state_lock:
        session = demo.run
        if session is None or not session.active or observation.run_id != session.id:
            return _deny(action, event_id, device_id, "全系统演示未启动或已结束，无法执行处置。")
        if session.scenario == "device_monitoring":
            return _deny(action, event_id, device_id, "本轮处置方案由 AI Mission 的操作员审核。")
        if session.ai_takeover:
            return _deny(action, event_id, device_id, "当前处于人工接管，Agent 仅提供建议，不执行处置。")
        if confidence < config.min_confidence:
            return _deny(
                action, event_id, device_id,
                f"模型置信度 {confidence:.2f} 低于阈值 {config.min_confidence:.2f}，策略层不执行处置。",
            )
        try:
            device = digital_twin.device_metadata(device_id)
        except HTTPException:
            return _deny(action, event_id, device_id, "目标装置不存在。")
        if device["type"] != "tokamak":
            return _deny(action, event_id, device_id, "撕裂模处置仅适用于托卡马克装置。")

        state = digital_twin.current_state(device)
        now = monotonic()
        frame = digital_twin.telemetry_device(device, state, now, digital_twin.utc_timestamp())
        current_phase = frame["phase"]
        incident = session.tearing_mode
        if session.fault_at is not None or (incident is not None and incident.severity == "protection"):
            return PolicyResult(
                allowed=False, action=action, status="skipped",
                message="本轮已触发保护降功率，不能重复执行。",
                event_id=incident.id if incident else event_id,
                device_id=device_id, severity="protect", incident=_incident_view(incident),
            )
        if current_phase != "flat_top":
            return _deny(action, event_id, device_id, "目标装置未处于平顶期，策略层不执行撕裂模处置。")
        if incident is not None and incident.device_id != device_id:
            return _deny(
                action, event_id, device_id,
                f"当前已有其他装置（{incident.device_id}）的撕裂模事件，不能覆盖。",
            )

        if session.scenario == "auto_tearing_mode" and config.policy_guard:
            signal = session.mock_signal
            if decision == "warn" and signal < demo.MOCK_WARNING_THRESHOLD:
                return _deny(
                    action, event_id, device_id,
                    "自动演示的 Mock 信号尚未达到预警阈值 0.35，策略层不执行预警。",
                )
            if decision == "protect":
                if signal < demo.MOCK_PROTECTION_THRESHOLD:
                    return _deny(
                        action, event_id, device_id,
                        "自动演示的 Mock 信号尚未达到保护阈值 0.70，策略层不执行保护。",
                    )
                if (
                    session.mock_threshold_since is None
                    or now - session.mock_threshold_since < demo.MOCK_PROTECTION_DWELL_SECONDS
                ):
                    return _deny(
                        action, event_id, device_id,
                        "保护阈值持续时间不足 1 演示秒，策略层暂不执行保护。",
                    )

        if decision == "warn":
            if incident is not None:
                return PolicyResult(
                    allowed=True, action=action, status="skipped",
                    message="已有撕裂模预警，保持当前工况并持续观察。",
                    event_id=incident.id, device_id=device_id, severity="warn",
                    incident=_incident_view(incident),
                )
            if not apply:
                return PolicyResult(
                    allowed=True, action=action, status="proposed",
                    message="策略检查通过；本次仅生成预警建议，未执行处置（apply=false）。",
                    event_id=event_id, device_id=device_id, severity="warn",
                )
            demo.start_tearing_warning(
                session, frame, now, "agent", event_id=event_id,
                message=_policy_message(metadata, "warn", "系统管理 Agent 检测到撕裂模风险，触发预警。"),
                ai=metadata,
            )
            applied = session.tearing_mode
            demo.frame_at(session, now, observe_mock=False)
            return PolicyResult(
                allowed=True, action=action, status="applied",
                message="策略层已执行撕裂模预警：保持当前工况并观察。",
                event_id=applied.id if applied else event_id,
                device_id=device_id, severity="warn", incident=_incident_view(applied),
            )

        # decision == "protect"
        target_event_id = incident.id if incident is not None else event_id
        if not apply:
            return PolicyResult(
                allowed=True, action=action, status="proposed",
                message="策略检查通过；本次仅生成保护建议，未执行处置（apply=false）。",
                event_id=target_event_id, device_id=device_id, severity="protect",
                incident=_incident_view(incident),
            )
        protection_incident = incident or demo.TearingModeEvent(device_id, "agent", id=event_id)
        demo.protect_from_tearing_mode(
            session, device, state, now, frame, protection_incident,
            message=_policy_message(metadata, "protect", "系统管理 Agent 判断撕裂模风险升级，触发保护降功率。"),
            ai=metadata,
        )
        applied = session.tearing_mode
        demo.frame_at(session, now, observe_mock=False)
        return PolicyResult(
            allowed=True, action=action, status="applied",
            message="策略层已执行保护降功率并锁定后续脉冲。",
            event_id=applied.id if applied else target_event_id,
            device_id=device_id, severity="protect", incident=_incident_view(applied),
        )
