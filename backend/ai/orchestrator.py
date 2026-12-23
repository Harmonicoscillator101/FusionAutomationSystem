"""Coordinator + sub-agent orchestration for the real FAS system management Agent.

One analysis cycle:

1. take one telemetry snapshot under the digital-twin lock and mint an event ID;
2. run Plasma, then Magnet/Thermal/Electrical in parallel, then Safety;
3. let the Coordinator call whitelisted tools and produce a final decision;
4. pass the decision through the deterministic policy layer;
5. write an audit record and a unified AI Mission event.

Any provider/schema failure falls back to the deterministic Mock analysis and
records a ``model_fallback`` event.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Lock
from time import monotonic, perf_counter
from typing import Any
from uuid import uuid4

from fastapi import HTTPException

from .. import demo, device_agents, digital_twin
from . import mock
from .audit import audit_log
from .config import AIConfig, get_config
from .policy import (
    DECISION_LABELS, SEVERITY_RANK, apply_decision, auto_required_decision,
)
from .providers import ModelProvider, ProviderError, build_provider
from .schemas import (
    AgentRole, AgentRunResult, Decision, DeviceObservation, Handoff, IncidentObservation,
    ModelResponse, Observation, PolicyResult, RunTrigger, SubAgentFinding, ToolCallRecord,
)
from .tools import TOOL_DEFINITIONS, ToolContext, execute_tool


class AnalysisBusy(RuntimeError):
    """Raised when another Agent analysis is already in flight."""


_RUN_LOCK = Lock()
ROLE_LABELS: dict[str, str] = {
    "plasma": "等离子体",
    "magnet": "磁体",
    "thermal": "热",
    "electrical": "电力",
    "safety": "安全",
}
ALLOWED_DECISIONS = {"observe", "warn", "protect"}
RETRYABLE_PROVIDER_CODES = {"invalid_response", "rate_limit", "connection"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_busy() -> bool:
    return _RUN_LOCK.locked()


def _decision_label(decision: str | None) -> str:
    return DECISION_LABELS.get(decision or "", "观察")


def _target_device_id(device_id: str | None) -> str:
    requested = (device_id or "").strip() or demo.FAULT_DEVICE
    if requested not in digital_twin.DEVICES:
        raise HTTPException(404, f"未知装置：{requested}")
    digital_twin.get_ready_device(requested)
    return requested


def _pulse_summary(pulse: dict | None) -> dict | None:
    if not pulse:
        return None
    return {
        "phase": pulse.get("phase"),
        "elapsed_seconds": pulse.get("elapsed_seconds"),
        "actual_inputs": pulse.get("actual_inputs"),
        "gross_energy_mwh": pulse.get("gross_energy_mwh"),
        "can_start": pulse.get("can_start"),
        "can_stop": pulse.get("can_stop"),
    }


def build_observation(target_device_id: str, event_id: str) -> Observation:
    """Snapshot telemetry and demonstration state under one lock."""

    with digital_twin.state_lock:
        session = demo.run
        active = bool(session and session.active)
        now = monotonic()
        sampled_at = digital_twin.utc_timestamp()
        frames = list(digital_twin.telemetry_frames(now, sampled_at))
        devices: list[DeviceObservation] = []
        for frame in frames:
            device = frame["device"]
            outputs = frame["outputs"]
            tearing_signal = None
            if (
                active
                and session is not None
                and session.scenario == "auto_tearing_mode"
                and device["id"] == demo.FAULT_DEVICE
            ):
                tearing_signal = round(session.mock_signal, 3)
            devices.append(
                DeviceObservation(
                    device_id=device["id"],
                    name=device["name"],
                    type=device["type"],
                    type_label=device.get("type_label", ""),
                    phase=frame["phase"],
                    fault=bool(frame.get("demo", {}).get("fault", False)),
                    run_id=frame.get("demo", {}).get("run_id") if frame.get("demo") else None,
                    condition=dict(frame["actual_inputs"]),
                    outputs={
                        "fusion_mw": outputs.get("fusion_mw"),
                        "neutron_mw": outputs.get("neutron_mw"),
                        "gross_electric_mwe": outputs.get("gross_electric_mwe"),
                        "auxiliary_mw": outputs.get("auxiliary_mw"),
                        "net_electric_mwe": outputs.get("net_electric_mwe"),
                        "plasma_thermal_energy_mj": outputs.get("plasma_thermal_energy_mj"),
                        "electric_efficiency": outputs.get("electric_efficiency"),
                    },
                    pulse=_pulse_summary(frame.get("pulse")),
                    tearing_signal=tearing_signal,
                    risks=list(frame.get("risks", [])),
                    risk_summary=dict(frame.get("risk_summary", {})),
                )
            )
        target = next((item for item in devices if item.device_id == target_device_id), None)
        if target is None:
            raise HTTPException(404, f"未知装置：{target_device_id}")

        if active and session is not None:
            demand = session.demand_mw
            net = round(sum((item.outputs.get("net_electric_mwe") or 0.0) for item in devices), 3)
            gross = round(sum((item.outputs.get("gross_electric_mwe") or 0.0) for item in devices), 3)
            storage = session.storage.snapshot(session.storage.dispatch(net, demand, demo.TICK_SECONDS))
            elapsed = round(now - session.started, 3)
            grid = {
                "city": demo.CITY_NAME,
                "virtual_grid_point": demo.VIRTUAL_GRID_POINT,
                "demand_mw": demand,
                "supply_mw": net,
                **demo.city_balance(net, demand, storage["discharge_mw"]),
                "storage": storage,
                "gross_mwe": gross,
                "demand_mode": session.demand_mode,
                "device_count": len(devices),
            }
            incident = None
            if session.tearing_mode is not None:
                warning_until = session.tearing_mode.warning_until
                incident = IncidentObservation(
                    event_id=session.tearing_mode.id,
                    device_id=session.tearing_mode.device_id,
                    severity="warn" if session.tearing_mode.severity == "warning" else "protect",
                    source=session.tearing_mode.source,
                    warning_until_seconds=(
                        round(warning_until - session.started, 3) if warning_until is not None else None
                    ),
                )
            protection_used = bool(
                session.fault_at is not None
                or (session.tearing_mode is not None and session.tearing_mode.severity == "protection")
            )
            mock_signal = round(session.mock_signal, 3) if session.scenario == "auto_tearing_mode" else None
            threshold_since = None
            if (
                session.scenario == "auto_tearing_mode"
                and session.mock_threshold_since is not None
            ):
                threshold_since = round(session.mock_threshold_since - session.started, 3)
            takeover = bool(session.ai_takeover)
            if (
                not takeover
                and not protection_used
                and target.type == "tokamak"
                and target.phase == "flat_top"
            ):
                allowed_actions = ["observe", "warn", "protect"]
            else:
                allowed_actions = ["observe"]
        else:
            elapsed = None
            grid = {
                "city": demo.CITY_NAME,
                "virtual_grid_point": demo.VIRTUAL_GRID_POINT,
                "demand_mw": None,
                "supply_mw": None,
                "shortfall_mw": None,
                "generation_deficit_mw": None,
                "served_mw": None,
                "storage": demo.storage_snapshot(session),
                "gross_mwe": None,
                "demand_mode": None,
                "device_count": len(devices),
            }
            incident = None
            protection_used = False
            mock_signal = None
            threshold_since = None
            takeover = False
            allowed_actions = ["observe"]

        return Observation(
            decision_mode=session.decision_mode if active and session else None,
            event_id=event_id,
            run_id=session.id if active and session is not None else None,
            active=active,
            scenario=session.scenario if active and session is not None else None,
            sampled_at=sampled_at,
            elapsed_seconds=elapsed,
            target_device_id=target_device_id,
            devices=devices,
            grid=grid,
            incident=incident,
            mock_tearing_signal=mock_signal,
            mock_threshold_since_seconds=threshold_since,
            protection_used=protection_used,
            takeover=takeover,
            allowed_actions=allowed_actions,
        )


def _target(observation: Observation) -> DeviceObservation:
    target = next((item for item in observation.devices if item.device_id == observation.target_device_id), None)
    if target is None:
        raise ProviderError("目标装置不在本次快照中", code="invalid_response")
    return target


def _highest_risk_id(observation: Observation) -> str | None:
    target = _target(observation)
    rank = {"protection": 4, "warning": 3, "watch": 2, "unknown": 1, "normal": 0}
    risk = max(target.risks, key=lambda item: rank.get(item.get("state", "unknown"), 1), default=None)
    return risk.get("risk_id") if risk and risk.get("state") in {"watch", "warning", "protection"} else None


def _magnetic_reference(target: DeviceObservation) -> dict[str, Any]:
    try:
        metadata = digital_twin.device_metadata(target.device_id)
        model = metadata.get("model")
        if model:
            return device_agents.magnetic_reference(model)
    except Exception:
        pass
    return {}


def _subagent_payload(
    observation: Observation, role: AgentRole, findings: list[SubAgentFinding] | None = None,
) -> dict[str, Any]:
    target = _target(observation)
    common: dict[str, Any] = {
        "event_id": observation.event_id,
        "device_id": observation.target_device_id,
        "role": role,
        "scenario": observation.scenario,
        "active": observation.active,
        "target": {
            "name": target.name,
            "type": target.type,
            "phase": target.phase,
            "fault": target.fault,
            "condition": target.condition,
            "outputs": target.outputs,
            "pulse": target.pulse,
            "risks": target.risks,
            "risk_summary": target.risk_summary,
        },
        "incident": observation.incident.model_dump() if observation.incident else None,
    }
    if role == "plasma":
        return {
            **common,
            "tearing_signal": observation.mock_tearing_signal,
            "protection_used": observation.protection_used,
            "allowed_actions": observation.allowed_actions,
        }
    if role == "magnet":
        return {
            **common,
            "tearing_signal": observation.mock_tearing_signal,
            "threshold_since_seconds": observation.mock_threshold_since_seconds,
            "elapsed_seconds": observation.elapsed_seconds,
            "field_reference": _magnetic_reference(target),
        }
    if role == "thermal":
        return {
            **common,
            "electron_temperature_kev": target.condition.get("te"),
            "ion_temperature_kev": target.condition.get("ti"),
            "plasma_thermal_energy_mj": target.outputs.get("plasma_thermal_energy_mj"),
            "ramp_trend": (target.pulse or {}).get("phase", target.phase),
        }
    if role == "electrical":
        return {
            **common,
            "gross_electric_mwe": target.outputs.get("gross_electric_mwe"),
            "auxiliary_mw": target.outputs.get("auxiliary_mw"),
            "net_electric_mwe": target.outputs.get("net_electric_mwe"),
            "grid": observation.grid,
        }
    return {
        **common,
        "protection_used": observation.protection_used,
        "takeover": observation.takeover,
        "allowed_actions": observation.allowed_actions,
        "mock_tearing_signal": observation.mock_tearing_signal,
        "sub_agent_findings": [finding.model_dump(mode="json") for finding in (findings or [])],
    }


def _subagent_system(role: AgentRole, observation: Observation) -> str:
    label = ROLE_LABELS[role]
    role_focus = {
        "plasma": "关注运行阶段、温度/密度、聚变与中子功率，判断是否存在异常候选。",
        "magnet": "关注撕裂模信号、阈值持续时间、磁场参考与脉冲阶段，判断磁体风险。",
        "thermal": "关注电子/离子温度、等离子体热储能和阶段趋势，判断热负荷风险。",
        "electrical": "核对净出力、城市需求、库存剩余量和补供后的缺口；库存为 low 或 empty 时上报电力预警。",
        "safety": "汇总所有子 Agent 结论，结合保护锁、人工接管和允许动作给出最终安全等级。",
    }[role]
    return (
        f"你是 FAS 聚变自动化系统的{label}子 Agent。{role_focus}\n"
        "你只分析输入 JSON 中提供的数据，不得编造数值，也不要调用工具。\n"
        "只输出一个 JSON 对象，不要 Markdown、代码块或额外解释。字段：\n"
        "{\n"
        f'  "role": "{role}",\n'
        f'  "event_id": "{observation.event_id}",\n'
        f'  "device_id": "{observation.target_device_id}",\n'
        '  "decision": "observe | warn | protect",\n'
        '  "confidence": 0.0,\n'
        '  "evidence": ["2 到 4 条中文证据，引用输入中的数值"],\n'
        '  "recommendation": "一句中文建议",\n'
        '  "reason": "一句中文总结"\n'
        "}\n"
        "decision 只能取 observe、warn、protect。"
    )


def _run_subagent(
    provider: ModelProvider, observation: Observation, role: AgentRole,
    config: AIConfig, findings: list[SubAgentFinding] | None = None,
) -> SubAgentFinding:
    payload = _subagent_payload(observation, role, findings)
    response = _respond_with_retry(
        provider,
        system=_subagent_system(role, observation),
        input=[{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
        tools=[],
        config=config,
    )
    if response.decision is None:
        raise ProviderError(f"{role} 子 Agent 未返回 decision", code="invalid_response")
    evidence = [item for item in response.evidence if item]
    if not evidence and response.reason:
        evidence = [response.reason]
    recommendation = response.recommendation or response.reason or "保持监测。"
    return SubAgentFinding(
        role=role,
        event_id=observation.event_id,
        device_id=observation.target_device_id,
        severity=response.decision,
        confidence=response.confidence,
        evidence=evidence[:4],
        recommendation=recommendation,
    )


def _respond_with_retry(
    provider: ModelProvider, *, system: str, input: list[dict], tools: list[dict], config: AIConfig,
) -> ModelResponse:
    """Retry a malformed or transient model turn a bounded number of times."""

    attempts = max(0, config.max_retries) + 1
    last_error: ProviderError | None = None
    for attempt in range(attempts):
        try:
            return provider.respond(system=system, input=input, tools=tools)
        except ProviderError as error:
            last_error = error
            if attempt >= attempts - 1 or error.code not in RETRYABLE_PROVIDER_CODES:
                raise
    raise last_error or ProviderError("模型调用失败", code="provider_error")


def _run_subagents(
    provider: ModelProvider, observation: Observation, config: AIConfig,
) -> list[SubAgentFinding]:
    plasma = _run_subagent(provider, observation, "plasma", config)
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="fas-subagent") as pool:
        futures = {
            role: pool.submit(_run_subagent, provider, observation, role, config)
            for role in ("magnet", "thermal", "electrical")
        }
        parallel = {role: future.result() for role, future in futures.items()}
    prior = [plasma, parallel["magnet"], parallel["thermal"], parallel["electrical"]]
    safety = _run_subagent(provider, observation, "safety", config, prior)
    return [*prior, safety]


def _coordinator_system(observation: Observation, config: AIConfig) -> str:
    target = _target(observation)
    scenario_rules = (
        "当前是自动演示场景：Mock 撕裂模信号 >= 0.35 时应给 warn；>= 0.70 且持续至少 1 演示秒时应给 protect；"
        "不要提前给 protect。策略安全网还会复核阈值。"
        if observation.scenario == "auto_tearing_mode"
        else "当前是手动场景：依据遥测和子 Agent 证据判断；只有目标为处于平顶期的托卡马克时才可给 warn/protect。"
    )
    if observation.decision_mode == "live":
        scenario_rules = (
            "当前由真实模型判定，输入为数字孪生的模拟撕裂模信号。"
            "结合最新遥测、信号趋势和子 Agent 的证据决定观察、预警或保护。"
            "0.35 是允许预警的下限，0.70 且持续至少 1 演示秒是允许保护的下限。"
        )
    return (
        "你是 FAS 的“系统管理 Agent”（Coordinator），负责聚变装置、虚拟并网点和示范城市的系统级管理。"
        "你只能观察、判断、解释和提出动作；不能直接修改装置状态，所有动作必须由确定性策略层校验后执行。\n"
        "电力子 Agent 依据实时缺口自动调度库存。可通过 read_city_supply 核对补供及低库存告警。装置决策仍依据装置工况。\n"
        f"本次目标装置：{target.name}（{observation.target_device_id}，{target.type}），当前阶段：{target.phase}。"
        f"事件 ID：{observation.event_id}。\n"
        f"{scenario_rules}\n"
        "风险目录包含密度极限、等离子体压力、热负荷、磁体失超裕度、真空异常以及装置特有风险。先读取风险对象，引用 risk_id、value、threshold 和 state 作为证据。\n"
        "决策规则：\n"
        "1. decision 只能是 observe、warn、protect；confidence 取 0 到 1。\n"
        f"2. 若 decision 不是 observe，confidence 必须不低于 {config.min_confidence:.2f}，否则策略层不会执行。\n"
        "3. 若保护已触发、人工接管中、目标不是托卡马克或不在平顶期，只能给 observe。\n"
        "4. 在最终决策前，至少调用一次只读工具核对当前状态，例如 read_city_supply、read_device_agent 或 read_device_telemetry；"
        "最多调用 1 到 2 轮工具，不要重复调用同一个工具，拿到足够信息后立即输出最终 JSON。\n"
        "5. 触发类工具（trigger_tearing_warning、trigger_tearing_protection、propose_protection）只登记提案；"
        "最终是否执行由策略层根据你的最终 decision 决定。\n"
        "6. 每次调用工具后，你会收到工具结果；继续分析，直到输出最终 JSON。\n"
        "7. 最终只输出一个 JSON 对象，不要 Markdown、代码块或 JSON 以外文字。字段：\n"
        '{"decision":"observe|warn|protect","confidence":0.0,"event_id":"'
        + observation.event_id
        + '","reason":"中文判断依据","handoff":"plasma|magnet|thermal|electrical|safety|human","tool_calls":[]}\n'
        "8. event_id 必须等于提供的事件 ID。reason 要说明关键数据和判断；handoff 表示建议后续交接对象。\n"
        "9. 不要编造未提供的遥测数值；不确定时先调用只读工具或给 observe。"
    )


def _tool_record(call, execution) -> ToolCallRecord:
    return ToolCallRecord(
        id=call.id,
        name=call.name,
        arguments=call.arguments,
        ok=execution.ok,
        proposed=execution.proposed,
        summary=execution.summary,
    )


def _run_coordinator(
    provider: ModelProvider, observation: Observation, findings: list[SubAgentFinding],
    config: AIConfig, event_id: str, audit_id: str, trigger: RunTrigger,
) -> tuple[ModelResponse, list[ToolCallRecord]]:
    target = _target(observation)
    tool_meta = {
        "event_id": event_id,
        "audit_id": audit_id,
        "trigger": trigger,
        "mode": config.mode,
        "requested_mode": config.requested_mode,
        "provider": config.provider,
        "model": config.model,
        "source": "model",
        "stage": "tool",
        "target_device_id": observation.target_device_id,
    }
    context = ToolContext(
        event_id=event_id,
        target_device_id=observation.target_device_id,
        run_id=observation.run_id,
        trigger=trigger,
        apply=True,
        config=config,
        ai_metadata=tool_meta,
    )
    payload = {
        "event_id": event_id,
        "target_device_id": observation.target_device_id,
        "observation": observation.model_dump(mode="json"),
        "sub_agent_findings": [finding.model_dump(mode="json") for finding in findings],
        "constraints": {
            "min_confidence": config.min_confidence,
            "allowed_actions": observation.allowed_actions,
            "scenario": observation.scenario,
            "protection_used": observation.protection_used,
            "takeover": observation.takeover,
            "policy_guard": config.policy_guard,
        },
        "instruction": "请先调用至少一个只读工具核对当前状态，再输出最终 JSON 决策。",
    }
    messages: list[dict] = [{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
    system = _coordinator_system(observation, config)
    records: list[ToolCallRecord] = []
    final: ModelResponse | None = None
    max_rounds = max(1, config.max_tool_rounds)

    for round_index in range(max_rounds + 1):
        # The last round is deliberately tool-free JSON mode: if the model is
        # still browsing after the tool budget, force it to decide.
        offered_tools = TOOL_DEFINITIONS if round_index < max_rounds else []
        response = _respond_with_retry(
            provider, system=system, input=messages, tools=offered_tools, config=config,
        )
        if response.is_tool_turn:
            if not offered_tools:
                raise ProviderError("模型在工具调用轮次上限内没有给出最终决策", code="invalid_response")
            assistant_calls: list[dict[str, Any]] = []
            tool_messages: list[dict[str, Any]] = []
            for index, call in enumerate(response.tool_calls):
                call_id = call.id or f"call_{round_index}_{index}"
                execution = execute_tool(call.name, call.arguments, context)
                records.append(_tool_record(call, execution))
                assistant_calls.append({"id": call_id, "name": call.name, "arguments": call.arguments})
                tool_messages.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": call.name,
                    "content": json.dumps(execution.result, ensure_ascii=False, default=str),
                })
            messages.append({"role": "assistant", "content": "", "tool_calls": assistant_calls})
            messages.extend(tool_messages)
            messages.append({
                "role": "user",
                "content": (
                    "以上工具结果已返回。若信息足够，请立即输出最终 JSON 决策；"
                    "不要重复调用已经执行过的工具，也不要调用工具后再等待。"
                ),
            })
            continue
        final = response
        # A final JSON answer may also carry tool_calls; execute read tools and
        # record action proposals for the audit trail.  Policy still applies the
        # decision itself, so these calls cannot bypass it.
        seen = {
            (record.name, json.dumps(record.arguments, sort_keys=True, ensure_ascii=False))
            for record in records
        }
        seen_names = {record.name for record in records}
        for call in response.tool_calls:
            key = (call.name, json.dumps(call.arguments, sort_keys=True, ensure_ascii=False))
            if key in seen or call.name in seen_names:
                continue
            execution = execute_tool(call.name, call.arguments, context)
            records.append(_tool_record(call, execution))
            seen.add(key)
            seen_names.add(call.name)
        break

    if final is None or final.decision is None:
        raise ProviderError("模型没有返回最终决策", code="invalid_response")
    return final, records


def _fallback_meta(config: AIConfig, reason: str | None) -> tuple[str, bool, str | None]:
    if config.requested_mode == "live":
        return "fallback", True, reason or config.fallback_reason or "模型不可用"
    return "mock", False, None


def _ai_metadata(
    *, event_id: str, audit_id: str, trigger: RunTrigger, config: AIConfig,
    source: str, fallback: bool, fallback_reason: str | None,
    decision: Decision, confidence: float, reason: str, handoff: Handoff,
    target_device_id: str, tool_calls: list[ToolCallRecord],
) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "audit_id": audit_id,
        "trigger": trigger,
        "mode": config.mode,
        "requested_mode": config.requested_mode,
        "provider": config.provider,
        "model": config.model,
        "source": source,
        "fallback": fallback,
        "fallback_reason": fallback_reason,
        "decision": decision,
        "confidence": confidence,
        "reason": reason,
        "handoff": handoff,
        "target_device_id": target_device_id,
        "tool_calls": [record.name for record in tool_calls],
    }


def _log_system_event(
    result: AgentRunResult, observation: Observation, config: AIConfig,
    metadata: dict[str, Any], trigger: RunTrigger,
) -> None:
    """Append the Coordinator's summary/fallback event and refresh latest state."""

    policy = result.policy
    with digital_twin.state_lock:
        session = demo.run
        if session is None or not session.active or session.id != result.run_id:
            return
        now = monotonic()
        frame = None
        device_id = policy.device_id or result.target_device_id
        if device_id in digital_twin.DEVICES:
            device = digital_twin.device_metadata(device_id)
            frame = digital_twin.telemetry_device(
                device, digital_twin.current_state(device), now, digital_twin.utc_timestamp(),
            )
        incident = None
        if (
            policy.event_id
            and policy.status in {"applied", "skipped"}
            and session.tearing_mode is not None
            and session.tearing_mode.id == policy.event_id
        ):
            incident = session.tearing_mode

        label = _decision_label(result.decision)
        policy_tail = ""
        if policy.status == "applied":
            policy_tail = f" 策略层已执行：{policy.message}"
        elif policy.status == "proposed":
            policy_tail = f" 本次仅生成建议，未执行处置：{policy.message}"
        elif policy.status == "denied":
            policy_tail = f" 策略层未执行：{policy.message}"
        elif policy.status == "skipped" and result.decision != "observe":
            policy_tail = f" {policy.message}"

        if result.fallback:
            text = (
                f"模型不可用，已使用确定性回退：{result.fallback_reason or '模型调用失败'}。"
                f"回退建议 {label}（置信度 {result.confidence:.2f}）。{result.reason}{policy_tail}"
            )
        elif result.source == "mock":
            text = (
                f"Mock Agent 分析完成：建议 {label}（置信度 {result.confidence:.2f}）。"
                f"{result.reason}{policy_tail}"
            )
        else:
            text = (
                f"{config.provider}/{config.model} 系统管理 Agent 分析完成：建议 {label}"
                f"（置信度 {result.confidence:.2f}）。{result.reason}{policy_tail}"
            )
        session.log(now, "系统管理 Agent", text, frame, incident, ai=metadata)

        if trigger == "auto":
            if result.fallback:
                # Hand the automatic scenario back to the deterministic Mock
                # thresholds so the demonstration can always finish.
                session.ai_auto_disabled = True
                session.ai_auto_defer = False
                session.ai_auto_fallback = result.fallback_reason or "真实 Agent 不可用，已使用确定性回退。"
            elif policy.status == "applied" and policy.action == "trigger_tearing_protection":
                session.ai_auto_defer = False
                session.ai_auto_disabled = True
            elif session.ai_auto_defer:
                session.ai_auto_deadline = now + max(
                    config.timeout_seconds + config.auto_interval_seconds + 10.0,
                    config.auto_interval_seconds * 4,
                )
        if session.active:
            demo.frame_at(session, now, observe_mock=False)


def run_analysis(
    *, target_device_id: str | None = None, run_id: str | None = None,
    apply: bool = True, trigger: RunTrigger = "manual",
) -> AgentRunResult:
    """Run one complete system-management analysis cycle."""

    if not _RUN_LOCK.acquire(blocking=False):
        raise AnalysisBusy("已有 Agent 分析正在进行，请稍后再试。")
    started_perf = perf_counter()
    started_at = utc_now()
    try:
        target = _target_device_id(target_device_id)
        with digital_twin.state_lock:
            session = demo.run
            active_run_id = session.id if session and session.active else None
        if run_id is not None and run_id != active_run_id:
            raise HTTPException(409, "这次演示已结束或已被替换。")

        event_id = uuid4().hex
        audit_id = uuid4().hex
        config = get_config()
        observation = build_observation(target, event_id)

        provider: ModelProvider | None = None
        provider_error: str | None = None
        if config.requested_mode == "live" and config.mode == "live":
            try:
                provider = build_provider(config)
            except ProviderError as error:
                provider_error = error.message
            except Exception as error:  # pragma: no cover - defensive
                provider_error = f"模型客户端初始化失败（{type(error).__name__}）"

        findings: list[SubAgentFinding] = []
        tool_records: list[ToolCallRecord] = []
        decision: Decision
        confidence: float
        reason: str
        handoff: Handoff
        source: str
        fallback = False
        fallback_reason: str | None = None

        if provider is None:
            if config.requested_mode == "live":
                fallback = True
                fallback_reason = provider_error or config.fallback_reason or "真实模型不可用"
                source = "fallback"
            else:
                source = "mock"
            mock_result = mock.analyze(observation)
            decision = mock_result.decision
            confidence = mock_result.confidence
            reason = mock_result.reason
            handoff = mock_result.handoff
            findings = mock_result.findings
        else:
            try:
                findings = _run_subagents(provider, observation, config)
                final, tool_records = _run_coordinator(
                    provider, observation, findings, config, event_id, audit_id, trigger,
                )
                decision = final.decision  # type: ignore[assignment]
                confidence = final.confidence
                reason = final.reason or f"模型给出 {_decision_label(decision)} 建议。"
                handoff = final.handoff
                if decision not in ALLOWED_DECISIONS:
                    raise ProviderError(f"模型 decision 非法：{decision}", code="invalid_response")
                if decision != "observe" and confidence < config.min_confidence:
                    raise ProviderError(
                        f"模型置信度 {confidence:.2f} 低于阈值 {config.min_confidence:.2f}",
                        code="invalid_response",
                    )
                if observation.scenario == "auto_tearing_mode" and config.policy_guard:
                    required = auto_required_decision(observation)
                    if required is not None:
                        if observation.decision_mode != "live" and SEVERITY_RANK[decision] < SEVERITY_RANK[required]:
                            raise ProviderError(
                                f"模型决策 {_decision_label(decision)} 低于安全阈值要求 "
                                f"{_decision_label(required)}，使用确定性回退",
                                code="invalid_response",
                            )
                        if SEVERITY_RANK[decision] > SEVERITY_RANK[required]:
                            reason = (
                                f"{reason}（策略安全网将动作限制为{_decision_label(required)}）"
                            )
                            decision = required
                            handoff = "human" if required == "protect" else "safety"
                source = "model"
            except ProviderError as error:
                fallback = True
                fallback_reason = f"{error.message}（{error.code}）"
                source = "fallback"
                mock_result = mock.analyze(observation)
                decision = mock_result.decision
                confidence = mock_result.confidence
                reason = mock_result.reason
                handoff = mock_result.handoff
                findings = mock_result.findings
                tool_records = tool_records
            except Exception as error:  # pragma: no cover - defensive fallback
                fallback = True
                fallback_reason = f"模型调用异常（{type(error).__name__}）"
                source = "fallback"
                mock_result = mock.analyze(observation)
                decision = mock_result.decision
                confidence = mock_result.confidence
                reason = mock_result.reason
                handoff = mock_result.handoff
                findings = mock_result.findings

        metadata = _ai_metadata(
            event_id=event_id, audit_id=audit_id, trigger=trigger, config=config,
            source=source, fallback=fallback, fallback_reason=fallback_reason,
            decision=decision, confidence=confidence, reason=reason, handoff=handoff,
            target_device_id=observation.target_device_id, tool_calls=tool_records,
        )
        policy_result: PolicyResult = apply_decision(
            observation, decision=decision, confidence=confidence, reason=reason,
            config=config, apply=apply, metadata=metadata,
        )
        metadata["policy_action"] = policy_result.action
        metadata["policy_status"] = policy_result.status
        metadata["policy_event_id"] = policy_result.event_id
        finished_at = utc_now()
        result = AgentRunResult(
            event_id=event_id,
            audit_id=audit_id,
            run_id=observation.run_id,
            trigger=trigger,
            started_at=started_at,
            finished_at=finished_at,
            elapsed_ms=max(0, int(round((perf_counter() - started_perf) * 1000))),
            mode=config.mode,
            requested_mode=config.requested_mode,
            provider=config.provider,
            model=config.model,
            source=source,  # type: ignore[arg-type]
            fallback=fallback,
            fallback_reason=fallback_reason,
            target_device_id=observation.target_device_id,
            risk_id=_highest_risk_id(observation),
            decision=decision,
            confidence=confidence,
            reason=reason,
            handoff=handoff,
            findings=findings,
            tool_calls=tool_records,
            policy=policy_result,
            takeover=observation.takeover,
        )
        _log_system_event(result, observation, config, metadata, trigger)
        audit_log.append(result)
        return result
    finally:
        _RUN_LOCK.release()
