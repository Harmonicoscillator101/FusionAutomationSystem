"""Simulation incidents, operator proposals and their auditable state transitions."""

from uuid import uuid4

from fastapi import HTTPException

from .digital_twin import DEVICES, current_state, device_metadata, telemetry_device, utc_timestamp
from .frc_pulse import RESTART_DELAY_SECONDS, MS_PER_DEMO_SECOND
from .plasma import calculate_outputs, equilibrium_volumes
from .risks import crossed_threshold, evaluate_risks, risk_state


ACTIONS = {
    "continue": "继续监测",
    "clear_warning": "解除模拟预警",
    "hold": "暂停装置运行",
    "pause_next": "暂停下一发",
    "resume": "允许恢复运行",
    "keep_demand": "维持新需求并监测缺口",
    "restore_demand": "恢复变更前的需求",
    "reject": "驳回方案",
}
OPEN_REVIEWS = {"analyzing", "pending"}
INJECTION_PHASES = {"flat_top", "steady", "frc_compression", "frc_sustain"}
MONITORING_PHASES = INJECTION_PHASES | {"ramp_up", "frc_formation"}


def device_context(state):
    pulse = state.frc_pulse or state.pulse
    return {
        "cycle": state.demo_cycle, "pulse_started": pulse.started if pulse else None,
        "event_id": state.active_risk["event_id"] if state.active_risk else None,
        "held": state.held, "frc_mode": state.frc_mode,
    }


def queue_review(session, kind, title, options, recommended, evidence, *, device_id=None, event_id=None, context=None):
    previous = session.reviews.get(event_id)
    version = previous["version"] + 1 if previous else 1
    review = {
        "event_id": event_id or uuid4().hex,
        "version": version,
        "kind": kind, "title": title, "device_id": device_id,
        "status": "analyzing", "created_at": utc_timestamp(),
        "options": [{"id": action, "label": ACTIONS[action]} for action in (*options, "reject")],
        "recommended_action": recommended, "evidence": evidence,
        "context": context,
    }
    session.reviews[review["event_id"]] = review
    return review


def expire_review(review, reason):
    review.update(status="expired", expired_reason=reason)


def expire_device_reviews(session):
    for review in session.reviews.values():
        if review["status"] not in OPEN_REVIEWS or review["context"] is None:
            continue
        device_id = review["device_id"]
        if device_id not in DEVICES:
            expire_review(review, "装置已从演示移除。")
        elif device_context(current_state(device_metadata(device_id))) != review["context"]:
            expire_review(review, "装置工况或脉冲已更新，请重新分析。")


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
    if state.held or phase not in INJECTION_PHASES:
        raise HTTPException(409, "请等待装置进入平顶、稳态、压缩或短时维持阶段。")
    if device["type"] == "frc" and risk_id == "translation_tilt" and state.frc_mode != "pulse":
        raise HTTPException(409, "请切换到 FRC 脉冲工况后注入倾斜失稳。")
    if state.active_risk:
        raise HTTPException(409, "当前工况已有一次异常注入，请先处理该事件或等待下一发。")

    limit = risk["threshold"][severity]
    inverse = risk_id == "magnet_quench_margin"
    value = max(0.0, limit - 0.02) if inverse else limit + 0.02
    round_value = round(value, 3)
    injected = {**risk, "source": "injected", "value": round_value,
                "evidence": [f"模拟注入 {round_value:g}，阈值 {limit:g}"]}
    return open_incident(session, device, state, now, frame, injected, risk_state(injected))


def open_incident(session, device, state, now, frame, risk, severity, duration=0.0):
    protected = severity == "protection"
    previous = state.active_risk
    upgrading = bool(protected and previous and previous["risk_id"] == risk["risk_id"]
                     and previous["state"] == "warning")
    event_id = previous["event_id"] if upgrading else uuid4().hex
    injected_signal = previous.get("injected_signal") if upgrading else None
    if risk["source"] == "injected":
        injected_signal = {
            "source": "injected", "state": severity, "value": risk["value"],
            "evidence": risk["evidence"], "started": now,
        }
    state.active_risk = {
        "risk_id": risk["risk_id"], "event_id": event_id, "state": severity, "source": risk["source"],
        "started": now, "value": risk["value"], "evidence": risk["evidence"], "injected_signal": injected_signal,
    }
    state.record_change()
    signal = {key: risk[key] for key in ("risk_id", "label", "value", "threshold", "unit", "source")}
    signal["duration_seconds"] = round(duration, 2)
    stage = "escalated" if upgrading else "detected"
    session.log(now, "装置监测", f"{risk['label']}达到{'保护' if severity == 'protection' else '预警'}阈值。",
                frame, operation={"event_id": event_id, "severity": severity, "signal": signal, "stage": stage})

    if protected:
        pause_device(state, now)
        after = telemetry_device(device, state, now, utc_timestamp())
        message = ("本地规则提前结束本次 FRC 脉冲并暂停下一发，进入保护衰减。"
                   if state.frc_pulse else "本地规则启动模拟保护停机或降功率。")
        session.log(now, "安全子 Agent", message, after,
                    operation={"event_id": event_id, "severity": severity, "signal": signal, "stage": "protected"})
    pause = "pause_next" if state.frc_pulse else "hold"
    options = (pause, "resume") if protected else ("continue", pause)
    if not protected and risk["source"] == "injected" and frame["phase"] == "steady":
        options += ("clear_warning",)
    review = queue_review(
        session, "instability", f"{device['name']} · {risk['label']}", options, pause if protected else "continue",
        {"signal": signal, "phase": frame["phase"], "severity": severity, "local_protection": protected,
         "net_before_mw": frame["outputs"]["net_electric_mwe"], "frc_pulse": frame.get("frc_pulse")},
        device_id=device["id"], event_id=event_id, context=device_context(state),
    )
    if state.frc_pulse and not upgrading:
        session.pulse_events[device["id"]] = event_id
        session.pulse_samples[device["id"]] = frame["frc_pulse"]["elapsed_ms"]
    return review


def monitor_risks(session, device, state, frame, now):
    operating = frame["phase"] in MONITORING_PHASES and not state.held
    previous = state.risk_crossings
    state.risk_crossings = {}
    candidates = []
    incident = state.active_risk
    for risk in frame["risks"]:
        if incident and incident["source"] == "derived" and incident["risk_id"] == risk["risk_id"]:
            if not state.held and risk["value"] is not None and not crossed_threshold(risk, "clear"):
                state.active_risk = None
                state.record_change()
                session.log(now, "装置监测", f"{risk['label']}已回到解除阈值内。", frame,
                            operation={"event_id": incident["event_id"], "stage": "cleared"})
        if not operating:
            continue
        for level in ("protection", "warning"):
            if crossed_threshold(risk, level):
                key = (risk["risk_id"], level)
                since = previous.get(key, now)
                state.risk_crossings[key] = since
                duration = now - since
                if duration >= risk["dwell_seconds"]:
                    candidates.append((level, risk, duration))
    if not candidates or state.held:
        return None
    severity, risk, duration = min(candidates, key=lambda item: item[0] != "protection")
    if state.active_risk and (severity == "warning" or state.active_risk["state"] == "protection"):
        return None
    return open_incident(session, device, state, now, frame, risk, severity, duration)


def can_clear_warning(state):
    incident = state.active_risk
    return bool(incident and incident["source"] == "injected" and incident["state"] == "warning"
                and not state.held and not (state.pulse or state.frc_pulse))


def blocking_resume_risk(device, state):
    projected = {
        "device": device, "inputs": state.inputs.model_dump(),
        "outputs": calculate_outputs(state.inputs, equilibrium_volumes(device["model"])),
        "phase": "flat_top" if state.pulse else "frc_sustain" if state.frc_pulse else "steady",
    }
    return next((risk for risk in evaluate_risks(projected) if risk["state"] == "protection"), None)


def track_pulse_event(session, device, frame, now):
    device_id = device["id"]
    event_id = session.pulse_events.get(device_id)
    pulse = frame.get("frc_pulse")
    if not event_id or not pulse:
        return
    elapsed = pulse["elapsed_ms"]
    complete = pulse["phase"] == "complete"
    if complete or elapsed - session.pulse_samples[device_id] >= 10:
        definition = session.reviews[event_id]["evidence"]["signal"]
        risk = next(item for item in frame["risks"] if item["risk_id"] == definition["risk_id"])
        reading = risk.get("injected_signal") if definition["source"] == "injected" else risk
        signal = {**definition, "value": reading["value"] if reading else None}
        session.log(now, "电力子 Agent", "脉冲结束，净出力归零。" if complete else "采样脉冲工况与净出力。",
                    frame, operation={"event_id": event_id, "signal": signal, "stage": "complete" if complete else "sample"})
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
            current = state.active_risk
            if action == "resume":
                if risk := blocking_resume_risk(device, state):
                    raise HTTPException(409, f"{risk['label']}仍超过保护阈值，请先调整装置参数。")
                session.resume_devices[device["id"]] = review["event_id"]
            elif action == "pause_next":
                state.held = True
                state.record_change()
            elif action == "hold":
                pause_device(state, now)
            if action == "clear_warning":
                if not can_clear_warning(state):
                    raise HTTPException(409, "当前没有可解除的轻度模拟预警。")
                state.active_risk = None
                state.record_change()
                session.log(now, "装置监测", "已解除轻度模拟异常，可再次注入。",
                            telemetry_device(device, state, now, utc_timestamp()),
                            operation={"event_id": current["event_id"], "stage": "cleared"})
            frame = telemetry_device(device, state, now, utc_timestamp())
    review.update(status="rejected" if action == "reject" else "decided", selected_action=action, decided_at=utc_timestamp())
    session.log(now, "操作员", ACTIONS[action], frame, operation={
        "event_id": review["event_id"], "stage": "decision", "review_version": review["version"],
    })
    return review


def frc_can_restart(state, now):
    pulse = state.frc_pulse
    return pulse is None or now >= pulse.started + pulse.end_ms / MS_PER_DEMO_SECOND + RESTART_DELAY_SECONDS
