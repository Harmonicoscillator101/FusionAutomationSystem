"""Whitelisted tools the Coordinator may call.

Read tools execute immediately.  Action tools never mutate the digital twin or
the demonstration on their own: they return a structured proposal and the
deterministic policy layer decides after the Coordinator's final decision.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from time import monotonic
from typing import Any

from fastapi import HTTPException

from .. import demo, device_agents, digital_twin
from .config import AIConfig


@dataclass
class ToolContext:
    event_id: str
    target_device_id: str
    run_id: str | None = None
    trigger: str = "manual"
    apply: bool = True
    config: AIConfig | None = None
    ai_metadata: dict | None = None


@dataclass
class ToolExecution:
    ok: bool
    result: dict
    summary: str
    proposed: bool = False


def _tool(name: str, description: str, parameters: dict, required: list[str] | None = None) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": parameters,
                "required": required or [],
                "additionalProperties": False,
            },
        },
    }


TOOL_DEFINITIONS: list[dict] = [
    _tool(
        "read_device_telemetry",
        "读取单台数字孪生装置当前快照：运行阶段、输入工况、输出功率、脉冲和故障标记。",
        {"device_id": {"type": "string", "description": "装置 ID，例如 tokamak-01"}},
        ["device_id"],
    ),
    _tool(
        "read_all_telemetry",
        "读取同一时点全部数字孪生装置的遥测。",
        {},
    ),
    _tool(
        "read_device_agent",
        "读取某台装置的 Agent 树、子 Agent 参数和当前状态。",
        {"device_id": {"type": "string", "description": "装置 ID"}},
        ["device_id"],
    ),
    _tool(
        "read_city_supply",
        "读取虚拟并网点、城市需求、电力库存、补供后的缺口和当前风险摘要。",
        {},
    ),
    _tool(
        "propose_protection",
        "生成保护建议对象。只形成提案，不直接修改装置状态；最终由策略层确认。",
        {
            "device_id": {"type": "string", "description": "目标装置 ID，默认当前分析装置"},
            "reason": {"type": "string", "description": "提出保护建议的依据"},
        },
    ),
    _tool(
        "trigger_tearing_warning",
        "提议触发轻度撕裂模预警。只登记提案；策略层会在最终决策为 warn 时执行。",
        {
            "device_id": {"type": "string", "description": "目标装置 ID，默认当前分析装置"},
            "reason": {"type": "string", "description": "预警依据"},
        },
    ),
    _tool(
        "trigger_tearing_protection",
        "提议触发严重撕裂模保护降功率。只登记提案；策略层会检查装置类型、平顶阶段、当前事件和本轮是否已保护。",
        {
            "device_id": {"type": "string", "description": "目标装置 ID，默认当前分析装置"},
            "reason": {"type": "string", "description": "保护依据"},
        },
    ),
    _tool(
        "record_agent_event",
        "向统一事件记录写入一条 Agent 备注，供 AI Mission 回放。",
        {"message": {"type": "string", "description": "事件说明，最多 300 字"}},
        ["message"],
    ),
]


TOOL_NAMES = frozenset(item["function"]["name"] for item in TOOL_DEFINITIONS)


def _device_id(arguments: dict, context: ToolContext) -> str:
    value = arguments.get("device_id")
    if value is None:
        return context.target_device_id
    if not isinstance(value, str) or not value.strip():
        raise ValueError("device_id 必须是非空字符串")
    return value.strip()


def _reason(arguments: dict) -> str | None:
    value = arguments.get("reason")
    return str(value).strip()[:500] if value is not None and str(value).strip() else None


def _read_device_telemetry(arguments: dict, context: ToolContext) -> ToolExecution:
    device_id = _device_id(arguments, context)
    frame = digital_twin.sample_telemetry(device_id)
    payload = {
        "device": frame["device"],
        "sampled_at": frame["sampled_at"],
        "phase": frame["phase"],
        "inputs": frame["inputs"],
        "actual_inputs": frame["actual_inputs"],
        "outputs": frame["outputs"],
        "pulse": frame["pulse"],
        "frc_pulse": frame.get("frc_pulse"),
        "risks": frame["risks"],
        "risk_summary": frame["risk_summary"],
        "demo": frame.get("demo"),
        "energy_fault": frame.get("energy_fault"),
    }
    return ToolExecution(
        True,
        payload,
        f"读取 {frame['device']['name']} 遥测：{frame['phase']}，净出力 {frame['outputs']['net_electric_mwe']} MW。",
    )


def _read_all_telemetry(arguments: dict, context: ToolContext) -> ToolExecution:
    payload = digital_twin.sample_telemetry(None)
    return ToolExecution(True, payload, f"读取全部 {len(payload['devices'])} 台装置遥测。")


def _read_device_agent(arguments: dict, context: ToolContext) -> ToolExecution:
    device_id = _device_id(arguments, context)
    payload = device_agents.read_device_agent(device_id)
    return ToolExecution(True, payload, f"读取 {device_id} 的 Agent 树与事件。")


def _read_city_supply(arguments: dict, context: ToolContext) -> ToolExecution:
    payload = demo.read_supply()
    if payload.get("active"):
        city = payload["city"]
        storage = payload["storage"]
        status = {"normal": "正常", "low": "库存不足", "empty": "库存耗尽"}[storage["status"]]
        summary = (
            f"读取城市供电：需求 {city['demand_mw']} MW，"
            f"缺口 {city['shortfall_mw']} MW，库存 {storage['soc']:.1%}（{status}），"
            f"库存补供 {storage['discharge_mw']:.3f} MW，装置风险 {payload['risk']['state']}。"
        )
    else:
        summary = "读取城市供电：演示尚未启动。"
    return ToolExecution(True, payload, summary)


def _proposal(name: str, arguments: dict, context: ToolContext, summary: str) -> ToolExecution:
    device_id = _device_id(arguments, context)
    reason = _reason(arguments) or "模型请求"
    payload = {
        "status": "proposed",
        "action": name,
        "device_id": device_id,
        "reason": reason,
        "event_id": context.event_id,
        "policy": "提案已登记，由确定性策略层在最终决策后确认并执行。",
    }
    return ToolExecution(True, payload, summary, proposed=True)


def _propose_protection(arguments: dict, context: ToolContext) -> ToolExecution:
    return _proposal("propose_protection", arguments, context, "生成保护建议对象（等待策略层确认）。")


def _trigger_warning(arguments: dict, context: ToolContext) -> ToolExecution:
    return _proposal(
        "trigger_tearing_warning", arguments, context,
        f"提议对 {_device_id(arguments, context)} 触发撕裂模预警（等待策略层确认）。",
    )


def _trigger_protection(arguments: dict, context: ToolContext) -> ToolExecution:
    return _proposal(
        "trigger_tearing_protection", arguments, context,
        f"提议对 {_device_id(arguments, context)} 触发撕裂模保护（等待策略层确认）。",
    )


def _record_agent_event(arguments: dict, context: ToolContext) -> ToolExecution:
    message = arguments.get("message")
    if not isinstance(message, str) or not message.strip():
        raise ValueError("message 必须是非空字符串")
    message = message.strip()[:300]
    with digital_twin.state_lock:
        session = demo.run
        if session is None or not session.active:
            return ToolExecution(False, {"ok": False, "error": "当前没有活动的全系统演示。"}, "未写入事件：演示未启动。")
        if context.run_id and session.id != context.run_id:
            return ToolExecution(False, {"ok": False, "error": "演示已结束或已被替换。"}, "未写入事件：演示已替换。")
        now = monotonic()
        frame = None
        device_id = context.target_device_id
        if device_id in digital_twin.DEVICES:
            device = digital_twin.device_metadata(device_id)
            frame = digital_twin.telemetry_device(
                device, digital_twin.current_state(device), now, digital_twin.utc_timestamp(),
            )
        incident = session.tearing_mode if session.tearing_mode and session.tearing_mode.device_id == device_id else None
        session.log(now, "系统管理 Agent", message, frame, incident, ai=context.ai_metadata)
        if session.active:
            demo.frame_at(session, now, observe_mock=False)
    return ToolExecution(True, {"ok": True, "event_id": context.event_id, "message": message}, "已写入统一事件记录。")


_HANDLERS = {
    "read_device_telemetry": _read_device_telemetry,
    "read_all_telemetry": _read_all_telemetry,
    "read_device_agent": _read_device_agent,
    "read_city_supply": _read_city_supply,
    "propose_protection": _propose_protection,
    "trigger_tearing_warning": _trigger_warning,
    "trigger_tearing_protection": _trigger_protection,
    "record_agent_event": _record_agent_event,
}


def execute_tool(name: str, arguments: dict | None, context: ToolContext) -> ToolExecution:
    """Execute one whitelisted tool; never raises to the orchestration loop."""

    arguments = arguments if isinstance(arguments, dict) else {}
    if name not in TOOL_NAMES or name not in _HANDLERS:
        return ToolExecution(
            False,
            {"ok": False, "error": f"工具不在白名单中：{name}"},
            f"拒绝未知工具 {name}（不在白名单中）。",
        )
    try:
        return _HANDLERS[name](arguments, context)
    except (HTTPException, ValueError, TypeError, KeyError) as error:
        detail = getattr(error, "detail", None) or str(error)
        return ToolExecution(False, {"ok": False, "error": detail}, f"{name} 执行失败：{detail}")


def tool_definitions() -> list[dict]:
    return json.loads(json.dumps(TOOL_DEFINITIONS, ensure_ascii=False))
