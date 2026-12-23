"""Simulation incidents, operator proposals and their auditable state transitions."""

from uuid import uuid4

from fastapi import HTTPException

from .digital_twin import DEVICES, current_state, device_metadata, telemetry_device, utc_timestamp
from .frc_pulse import RESTART_DELAY_SECONDS, MS_PER_DEMO_SECOND


ACTIONS = {
    "continue": "继续监测",
    "hold": "暂停装置运行",
    "pause_next": "暂停下一发",
    "resume": "允许恢复运行",
    "keep_demand": "维持新需求并监测缺口",
    "restore_demand": "恢复变更前的需求",
    "reject": "驳回方案",
}


def queue_review(session, now, kind, title, options, recommended, evidence, *, device_id=None, event_id=None):
    review = {
        "event_id": event_id or uuid4().hex,
        "kind": kind, "title": title, "device_id": device_id,
        "status": "analyzing", "created_at": utc_timestamp(),
        "options": [{"id": action, "label": ACTIONS[action]} for action in (*options, "reject")],
        "recommended_action": recommended, "evidence": evidence,
    }
    session.reviews[review["event_id"]] = review
    return review


def pause_device(state, now):
    state.held = True
    if state.frc_pulse:
        state.frc_pulse.end_early(now)
    if state.pulse:
        elapsed = state.pulse.elapsed(now)
        if elapsed < state.pulse.shutdown_at:
            state.pulse.shutdown_at = elapsed
            state.pulse.ramp_down_seconds = 3
    state.record_change()


def inject(session, device, state, now, risk_id, severity):
    frame = telemetry_device(device, state, now, utc_timestamp())
    risk = next((risk for risk in frame["risks"] if risk["risk_id"] == risk_id), None)
    if risk is None:
        raise HTTPException(422, "该装置不适用此异常。")
    phase = frame["phase"]
    if state.held or phase not in {"flat_top", "steady", "frc_compression", "frc_sustain"}:
        raise HTTPException(409, "请等待装置进入平顶、稳态、压缩或短时维持阶段。")
    if device["type"] == "frc" and risk_id == "translation_tilt" and state.frc_mode != "pulse":
        raise HTTPException(409, "请切换到 FRC 脉冲工况后注入倾斜失稳。")
    if state.injected_risk:
        raise HTTPException(409, "当前工况已有一次异常注入，请先处理该事件或等待下一发。")

    event_id = uuid4().hex
    limit = risk["threshold"][severity]
    inverse = risk_id == "magnet_quench_margin"
    value = max(0.0, limit - 0.02) if inverse else limit + 0.02
    protection_limit = risk["threshold"]["protection"]
    protected = value <= protection_limit if inverse else value >= protection_limit
    severity = "protection" if protected else "warning"
    state.injected_risk = {
        "risk_id": risk_id, "event_id": event_id, "state": severity,
        "value": round(value, 3),
        "evidence": [f"注入信号达到{ '保护' if severity == 'protection' else '预警' }阈值 {limit:g}"],
    }
    state.record_change()
    measured = telemetry_device(device, state, now, utc_timestamp())
    signal = {"risk_id": risk_id, "value": round(value, 3), "threshold": risk["threshold"], "unit": risk["unit"]}
    session.log(now, "装置监测", f"{risk['label']}达到{'保护' if severity == 'protection' else '预警'}阈值。",
                measured, operation={"event_id": event_id, "severity": severity, "signal": signal})

    if protected:
        pause_device(state, now)
        after = telemetry_device(device, state, now, utc_timestamp())
        message = ("本地规则提前结束本次 FRC 脉冲并暂停下一发，进入保护衰减。"
                   if state.frc_pulse else "本地规则启动模拟保护停机或降功率。")
        session.log(now, "安全子 Agent", message, after,
                    operation={"event_id": event_id, "severity": severity, "signal": signal})
    pause = "pause_next" if state.frc_pulse else "hold"
    review = queue_review(
        session, now, "instability", f"{device['name']} · {risk['label']}",
        (pause, "resume") if protected else ("continue", pause),
        pause if protected else "continue",
        {"signal": signal, "phase": phase, "severity": severity, "local_protection": protected,
         "net_before_mw": measured["outputs"]["net_electric_mwe"], "frc_pulse": measured.get("frc_pulse")},
        device_id=device["id"], event_id=event_id,
    )
    if state.frc_pulse:
        session.pulse_events[device["id"]] = event_id
        session.pulse_samples[device["id"]] = measured["frc_pulse"]["elapsed_ms"]
    return review


def track_pulse_event(session, device, frame, now):
    device_id = device["id"]
    event_id = session.pulse_events.get(device_id)
    pulse = frame.get("frc_pulse")
    if not event_id or not pulse:
        return
    elapsed = pulse["elapsed_ms"]
    complete = pulse["phase"] == "complete"
    if complete or elapsed - session.pulse_samples[device_id] >= 10:
        session.log(now, "电力子 Agent", "脉冲结束，净出力归零。" if complete else "采样脉冲工况与净出力。",
                    frame, operation={"event_id": event_id})
        session.pulse_samples[device_id] = elapsed
    if complete:
        review = session.reviews[event_id]
        review["pulse_result"] = {
            "duration_ms": elapsed, "ended_early": pulse["ended_early"],
            "net_after_mw": frame["outputs"]["net_electric_mwe"],
            "actual_inputs": frame["actual_inputs"],
        }
        del session.pulse_events[device_id]
        del session.pulse_samples[device_id]


def decide(session, review, action, now):
    if review["status"] != "pending":
        raise HTTPException(409, "方案正在分析或已经处理。")
    if action not in {option["id"] for option in review["options"]}:
        raise HTTPException(422, "此方案不支持该决策。")
    frame = None
    if review["kind"] == "demand":
        if action == "restore_demand":
            evidence = review["evidence"]
            if session.demand_revision != evidence["revision"]:
                raise HTTPException(409, "城市需求已再次修改。")
            session.demand_mw = evidence["previous_mw"]
            session.demand_mode = evidence["previous_mode"]
            session.demand_revision += 1
    elif review["device_id"]:
        if review["device_id"] not in DEVICES and action in {"hold", "pause_next", "resume"}:
            raise HTTPException(409, "装置已从演示移除。")
        if review["device_id"] in DEVICES:
            device = device_metadata(review["device_id"])
            state = current_state(device)
            current = state.injected_risk
            expected_event = review["evidence"].get("active_instability_id", review["event_id"])
            current_event = current["event_id"] if current else None
            if action == "resume" and (current_event != expected_event or not state.held):
                raise HTTPException(409, "装置状态已变化，请重新分析。")
            if action == "resume":
                session.resume_devices.add(device["id"])
            elif action == "pause_next":
                state.held = True
                state.record_change()
            elif action == "hold":
                pause_device(state, now)
            if action == "continue" and current and current["event_id"] == review["event_id"] and not state.frc_pulse:
                state.injected_risk = None
                state.record_change()
            frame = telemetry_device(device, state, now, utc_timestamp())
    review.update(status="rejected" if action == "reject" else "decided", selected_action=action, decided_at=utc_timestamp())
    session.log(now, "操作员", ACTIONS[action], frame, operation={"event_id": review["event_id"]})
    return review


def frc_can_restart(state, now):
    pulse = state.frc_pulse
    return pulse is None or now >= pulse.started + pulse.end_ms / MS_PER_DEMO_SECOND + RESTART_DELAY_SECONDS
