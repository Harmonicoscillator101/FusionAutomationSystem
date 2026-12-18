"""能源侧 Agent：决策层需求的多方案推演、异常参数侦测与“先斩后奏”。

只读 / 只改能源侧与数字孪生公开接口（`update_inputs`），不改 Mission 内部逻辑。
"""

from __future__ import annotations

import threading
import time
from math import isfinite
from uuid import uuid4

from .. import digital_twin
from ..digital_twin import (
    DEVICES,
    current_state,
    device_metadata,
    get_ready_device,
    state_lock,
    telemetry_device,
    utc_timestamp,
    update_inputs as patch_device_inputs,
)
from ..plasma import PlasmaInputs, calculate_outputs, equilibrium_volumes
from . import runtime
from .events import InjectedEvent
from .sites import STATIONS, station_by_id

_lock = threading.Lock()
_pending: dict | None = None
_last_result: dict | None = None
_advisories: list[dict] = []
_seen_shed: dict[str, float] = {}

class RequestConflict(Exception):
    """决策需求状态冲突（已有待批准需求、或批准时基线已变）：API 层映射为 HTTP 409。"""


THRESHOLDS = {
    "first": "任一参数偏离设计基线（出厂默认参数）≥ 20%（含边界，浮点容差 1e-9），或负荷倍率 ≥ 1.2，或线路降额 ≥ 20%，或站级升到一级告警：Agent 主动汇报风险与方案，等待人类确认",
    "second": "任一参数偏离设计基线 ≥ 50% 或超过硬上限（te>40 / ti>40 / ne>25），或负荷倍率 ≥ 1.5，或线路降额 ≥ 50%，或站级升到二级告警：Agent 先斩后奏（回退设计基线 / 自动切负荷）并事后补报",
}
# 装置物理校验硬上限（PlasmaInputs 上限 te/ti 80、ne 30），仅用于极端越界兜底；
# 判级以“相对设计基线（出厂默认参数）的偏离”为准，避免按固定 20/30 截断反而把毛电抬到 30 MW 以上；
# 也避免把“上一次未处理的注入值”当成基线，造成连续注入时二级回退到被污染的值。
BASELINE_SOURCE = "design_defaults"
HARD_CEILING = {"te": 40.0, "ti": 40.0, "ne": 25.0}
PARAM_MAX = {"te": 80.0, "ti": 80.0, "ne": 30.0}
FIRST_DEVIATION = 0.20
SECOND_DEVIATION = 0.50
# 0.1 量级参数做 +(1+0.2) 或 / 运算后，0.2 会算成 0.19999999999999996；
# 判级时统一加 1e-9 的容差，使“恰好 +20% / +50%”落在阈值之内而不是被舍入漏判。
DEVIATION_EPS = 1e-9
AUTO_SHED_RATIO = 0.30
BASELINE_KEYS = ("te", "ti", "ne", "fuel")


def _deviation(old: float, new: float) -> float:
    return abs(new - old) / max(old, 1e-6)


def _same_value(key: str, left, right) -> bool:
    if key == "fuel":
        return str(left) == str(right)
    try:
        return abs(float(left) - float(right)) < 1e-6
    except (TypeError, ValueError):
        return False


def _same_inputs(left: dict, right: dict) -> bool:
    keys = set(left) | set(right)
    return all(_same_value(key, left.get(key), right.get(key)) for key in keys)


def _fmt_inputs(values: dict) -> str:
    parts = []
    for key in ("te", "ti", "ne"):
        if key in values:
            parts.append(f"{key}={values[key]}")
    if "fuel" in values:
        parts.append(f"fuel={values['fuel']}")
    return " / ".join(parts)


def _safe_duration(value, default: float = 20.0) -> float:
    if value is None:
        value = default
    try:
        span = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("duration_seconds 必须是数字") from exc
    if not 1.0 <= span <= 300.0:
        raise ValueError("duration_seconds 须在 1–300 之间")
    return span


def _predict_gross(device_id: str, inputs: dict) -> float:
    device = device_metadata(device_id)
    model = PlasmaInputs.model_validate(inputs)
    outputs = calculate_outputs(model, equilibrium_volumes(device["model"]))
    return round(outputs["gross_electric_mwe"], 4)


def _read_device(device_id: str) -> dict:
    device = get_ready_device(device_id)
    with state_lock:
        state = current_state(device)
        frame = telemetry_device(device, state, time.monotonic(), utc_timestamp())
        return {
            "id": device_id,
            "type": device["type"],
            "station_id": _device_station(device_id),
            "model": device.get("model"),
            "phase": frame["phase"],
            "gross_mw": round(frame["outputs"]["gross_electric_mwe"], 4),
            "aux_mw": frame["outputs"].get("auxiliary_mw", 0.0),
            "inputs": frame["inputs"],
        }


def _design_baseline(device_id: str) -> dict:
    """设计基线：装置出厂默认参数；不随运行值或未处理注入漂移。"""

    defaults = DEVICES.get(device_id, {}).get("defaults") or {}
    if not defaults:
        return dict(_read_device(device_id)["inputs"])
    validated = PlasmaInputs(**defaults).model_dump()
    return {key: validated[key] for key in ("te", "ti", "ne", "fuel") if key in validated}


def _device_station(device_id: str) -> str | None:
    for station in STATIONS:
        if device_id in station.devices:
            return station.id
    return None


def _all_devices() -> list[dict]:
    return [_read_device(device_id) for device_id in DEVICES]


# —— 类型①：人类主动给出需求 ——

def create_request(payload: dict) -> dict:
    station_id = str(payload.get("station", ""))
    device_id = str(payload.get("device", ""))
    direction = str(payload.get("direction", "raise"))
    try:
        pct = float(payload.get("change_percent", 15))
    except (TypeError, ValueError) as exc:
        raise ValueError("change_percent 必须是数字") from exc
    if direction not in ("raise", "lower"):
        raise ValueError("direction 只能是 raise 或 lower")
    if not 5 <= pct <= 50:
        raise ValueError("change_percent 须在 5–50 之间")
    station = station_by_id(station_id)
    if device_id not in station.devices:
        raise ValueError(f"装置 {device_id} 不属于电站 {station_id}")
    base = _read_device(device_id)
    base_inputs = dict(base["inputs"])
    sign = 1.0 if direction == "raise" else -1.0
    specs = [
        ("A", "保守方案", 0.5, "low", "小幅调整，热负荷与约束裕度最大，出力变化约为目标的一半"),
        ("B", "推荐方案", 1.0, "medium", "按需求幅度调整，在出力目标与运行裕度之间取平衡"),
        ("C", "激进方案", 1.5, "high", "超调幅度最大，接近运行边界，存在约束破裂与热负荷超限风险"),
    ]
    options = []
    # 方案不得越过二级阈值（相对基线 +50%），也不得越过物理校验上限
    caps = {
        key: min(PARAM_MAX[key], max(float(base_inputs[key]), round(float(base_inputs[key]) * (1.0 + SECOND_DEVIATION), 2)))
        for key in ("te", "ti", "ne")
    }
    for option_id, label, factor, risk_level, rationale in specs:
        delta = sign * (pct / 100.0) * factor
        raw = {
            "te": base_inputs["te"] * (1 + delta * 0.8),
            "ti": base_inputs["ti"] * (1 + delta),
            "ne": base_inputs["ne"] * (1 + delta * 0.5),
        }
        changes = {
            "te": round(min(caps["te"], max(2.0, raw["te"])), 2),
            "ti": round(min(caps["ti"], max(2.0, raw["ti"])), 2),
            "ne": round(min(caps["ne"], max(2.0, raw["ne"])), 2),
        }
        clamped = any(changes[key] != round(raw[key], 2) for key in changes)
        theoretical = _predict_gross(device_id, base_inputs | changes)
        online = base["gross_mw"] > 0.005
        predicted = theoretical if online else 0.0
        if clamped:
            rationale = rationale + "；目标幅度触及相对基线的安全包络（+50%），已按包络上限截断"
        if not online:
            rationale = rationale + f"；装置当前阶段为 {base['phase']}，未并网出力，即使调参即刻毛电仍为 0 MW（模型静态估算 {theoretical} MW），需先启动装置"
        options.append({
            "id": option_id,
            "label": label,
            "recommended": option_id == "B",
            "changes": changes,
            "predicted_gross_mw": predicted,
            "theoretical_gross_mw": theoretical,
            "not_online": not online,
            "delta_mw": round(predicted - base["gross_mw"], 4),
            "risk": {"level": "high" if clamped and option_id == "C" else risk_level, "text": rationale},
        })
    proposal = {
        "id": uuid4().hex,
        "created_at": utc_timestamp(),
        "station": station_id,
        "city": station.city,
        "device": device_id,
        "direction": direction,
        "change_percent": pct,
        "request": payload.get("note", "") or f"决策层要求{'提升' if direction == 'raise' else '降低'} {device_id} 出力约 {pct:g}%",
        "baseline": {"inputs": base_inputs, "gross_mw": base["gross_mw"]},
        "options": options,
        "recommended": "B",
        "status": "pending",
    }
    global _pending
    with _lock:
        # 不允许静默覆盖：同一时刻只保留一条待批准需求，新的提交直接拒绝（HTTP 409）
        if _pending is not None:
            raise RequestConflict(
                f"已有待批准的决策需求（{_pending['device']} · {_pending['request']}），"
                "请先批准或否决后再提交新的需求"
            )
        _pending = proposal
    runtime.note_agent_event(
        f"收到决策层需求：{proposal['request']}。已调研 {device_id} 参数并给出 {len(options)} 个方案，推荐方案 B（预计毛电 {base['gross_mw']} → {options[1]['predicted_gross_mw']} MW），等待批准。",
        device_id=device_id,
        station_id=station_id,
        severity="info",
    )
    return proposal


def pending_request() -> dict | None:
    with _lock:
        return dict(_pending) if _pending else None


def approve_request(request_id: str, option_id: str) -> dict:
    global _pending, _last_result
    with _lock:
        if _pending is None or _pending["id"] != request_id:
            raise KeyError("没有对应的待批准需求")
        proposal = _pending
        option = next((item for item in proposal["options"] if item["id"] == option_id), None)
        if option is None:
            raise ValueError(f"未知方案 {option_id}")
        baseline_inputs = dict(proposal["baseline"]["inputs"])
    current_inputs = _read_device(proposal["device"])["inputs"]
    # 基线校验：方案里的 changes 是相对“提交需求那一刻”的装置参数算出的。
    # 若等待批准期间装置参数被别的操作（控制台 PATCH / 其他接口）改过，
    # 直接套用会把人家的修改硬覆盖掉，因此作废本条需求并提示重新提交。
    if not _same_inputs(current_inputs, baseline_inputs):
        note = (
            f"基线已变：{proposal['device']} 的装置参数在需求提交后已被修改，"
            "原方案不再适用，本需求已作废，未执行任何动作，请重新提交需求。"
        )
        with _lock:
            if _pending is not None and _pending["id"] == request_id:
                _pending = None
            _last_result = {
                "status": "superseded",
                "request_id": request_id,
                "message": note,
                "baseline": baseline_inputs,
                "current": current_inputs,
            }
        runtime.note_agent_event(note, device_id=proposal["device"], station_id=proposal["station"], severity="warn")
        raise RequestConflict(note)
    before = _read_device(proposal["device"])["gross_mw"]
    snapshot = patch_device_inputs(proposal["device"], option["changes"])
    after = round(snapshot["outputs"]["gross_electric_mwe"], 4)
    result = {
        "status": "applied",
        "request_id": request_id,
        "option_id": option_id,
        "option_label": option["label"],
        "device": proposal["device"],
        "station": proposal["station"],
        "city": proposal["city"],
        "changes": option["changes"],
        "before_gross_mw": before,
        "after_gross_mw": after,
        "delta_mw": round(after - before, 4),
        "message": f"已按方案 {option_id} 调整 {proposal['device']} 参数：{_fmt_inputs(option['changes'])}，毛电 {before} → {after} MW。",
    }
    with _lock:
        _pending = None
        _last_result = result
    runtime.note_agent_event(
        result["message"], device_id=proposal["device"], station_id=proposal["station"], severity="ok"
    )
    return result


def reject_request(request_id: str) -> dict:
    global _pending, _last_result
    with _lock:
        if _pending is None or _pending["id"] != request_id:
            raise KeyError("没有对应的待批准需求")
        proposal = _pending
        _pending = None
        _last_result = {"status": "rejected", "request_id": request_id, "message": "决策层已否决本次需求，装置参数保持不变。"}
    runtime.note_agent_event(
        f"决策层否决了 {proposal['device']} 的调参需求，参数保持不变。",
        device_id=proposal["device"],
        station_id=proposal["station"],
        severity="info",
    )
    return _last_result


# —— 类型②：外部异常参数（自由 JSON） ——

def submit_signal(payload: dict) -> dict:
    if not isinstance(payload, dict) or not payload:
        raise ValueError("请输入非空的 JSON 对象，例如 {\"device\":{\"id\":\"stellarator-01\",\"inputs\":{\"te\":22}}}")
    findings: list[dict] = []
    autonomous: list[dict] = []
    suggested: dict | None = None
    applied: dict = {}
    now = time.monotonic()
    shed_seconds: float = 30.0
    raw_device = payload.get("device")
    fault_block = raw_device if isinstance(raw_device, dict) and (raw_device.get("fault") or raw_device.get("anomaly")) else None
    if fault_block:
        device_id = str(fault_block.get("id") or payload.get("device_id") or "")
        if not device_id or device_id not in DEVICES:
            raise ValueError(f"未知装置 {device_id or '（空）'}")
        if fault_block.get("inputs") or fault_block.get("params"):
            # 以前这里会静默丢弃 inputs，调用方以为“故障 + 调参”都生效了；现在直接拒绝
            raise ValueError(
                "device.fault 与 device.inputs 不能同时给：device.fault 会触发保护停机并执行回退，"
                "inputs 不会生效；请拆成两次提交，或只保留其一"
            )
        duration = _safe_duration(fault_block.get("duration_seconds"), 20.0)
        shed_seconds = duration
        fault_raw = str(fault_block.get("fault") or fault_block.get("anomaly"))
        label = {
            "instability": "等离子体流体不稳定性",
            "wall_damage": "壁面破裂损坏",
            "disruption": "等离子体破裂",
        }.get(fault_raw, fault_raw)
        station_id = _device_station(device_id)
        before = _read_device(device_id)
        digital_twin.set_external_fault(device_id, f"异常：{label}", now + duration, station_id=station_id)
        time.sleep(0.6)
        after = _read_device(device_id)
        applied["device"] = {
            "id": device_id, "station": station_id, "fault": fault_raw, "label": label,
            "duration_seconds": duration, "gross_before_mw": before["gross_mw"], "gross_after_mw": after["gross_mw"],
        }
        findings.append({
            "severity": "critical",
            "title": f"装置 {device_id} 检测到{label}",
            "detail": f"异常越过第二阈值，装置立即停机隔离 {duration:g} 秒；毛电 {before['gross_mw']} → {after['gross_mw']} MW。",
            "suggestion": f"已先斩后奏：{device_id} 保护性停机隔离 {duration:g} 秒，到期自动恢复；期间监视所在站缺口与频率，事后人工复核。",
        })
        autonomous.append({
            "action": "装置保护性停机隔离",
            "detail": f"已先斩后奏：{device_id} 因{label}停机隔离 {duration:g} 秒，毛电 {before['gross_mw']} → {after['gross_mw']} MW，事后补报。",
        })
    device_block = None if fault_block else payload.get("device")
    if isinstance(device_block, dict):
        device_id = str(device_block.get("id") or payload.get("device_id") or "")
        changes = device_block.get("inputs") or device_block.get("params") or {}
        if not device_id or not isinstance(changes, dict) or not changes:
            raise ValueError("device 需要 {\"id\": \"...\", \"inputs\": {\"te\": ...}}，或用 {\"id\":\"...\",\"fault\":\"wall_damage\"} 模拟装置故障")
        if device_id not in DEVICES:
            raise ValueError(f"未知装置 {device_id}")
        unknown = [key for key in changes if key not in ("te", "ti", "ne", "fuel")]
        if unknown:
            raise ValueError(
                f"device.inputs 不支持参数 {', '.join(unknown)}；可调参数为 te / ti / ne / fuel；"
                "模拟流体不稳定性或壁面破裂请用 device.fault（instability / wall_damage / disruption）"
            )
        before = _read_device(device_id)
        cleaned = {key: changes[key] for key in ("te", "ti", "ne", "fuel") if key in changes}
        baseline = _design_baseline(device_id)
        try:
            patch_device_inputs(device_id, cleaned)
        except Exception as exc:  # noqa: BLE001 - 参数校验失败作为一条 finding 返回
            findings.append({
                "severity": "warn", "title": "装置参数未被接受",
                "detail": f"{device_id} 的输入 {cleaned} 校验失败：{exc}",
                "suggestion": "请检查参数取值范围（te/ti 2–80 keV，ne 2–30）。",
            })
        else:
            after = _read_device(device_id)
            applied["device"] = {"id": device_id, "changes": cleaned, "gross_before_mw": before["gross_mw"], "gross_after_mw": after["gross_mw"]}
            worst_deviation = 0.0
            worst_key = ""
            for key in ("te", "ti", "ne"):
                if key not in cleaned:
                    continue
                old = float(baseline[key])
                new = float(cleaned[key])
                deviation = _deviation(old, new)
                if deviation > worst_deviation:
                    worst_deviation, worst_key = deviation, key
            critical_param = any(
                float(cleaned.get(k, 0)) > limit for k, limit in HARD_CEILING.items()
            )
            if critical_param or worst_deviation >= SECOND_DEVIATION - DEVIATION_EPS:
                # 回退目标固定为设计基线（出厂默认），不是本次注入前的运行值；
                # 连续注入且前一次未处理时，运行值可能已被污染，不能作为安全回退点。
                revert = {key: baseline[key] for key in ("te", "ti", "ne") if key in baseline}
                restored = None
                try:
                    if any(not _same_value(key, after["inputs"].get(key), value) for key, value in revert.items()):
                        patch_device_inputs(device_id, revert)
                    restored = _read_device(device_id)
                except Exception:  # noqa: BLE001 - 回退失败要在 finding 里明说，不能假装成功
                    restored = None
                findings.append({
                    "severity": "critical",
                    "title": f"装置 {device_id} 参数越过安全边界",
                    "detail": (
                        f"{worst_key} 相对设计基线偏离 {worst_deviation * 100:.0f}%，新输入 {_fmt_inputs(cleaned)}；"
                        f"毛电 {before['gross_mw']} → {after['gross_mw']} MW。"
                    ),
                    "autonomous": True,
                    "suggestion": (
                        f"已先斩后奏：将 {device_id} 回退到设计基线（{_fmt_inputs(revert)}），"
                        + (f"毛电回到 {restored['gross_mw']} MW，" if restored else "但回退接口未成功，请立即人工处理，")
                        + "事后补报。"
                    ),
                })
                if restored is not None:
                    autonomous.append({
                        "action": "装置参数回退至设计基线",
                        "detail": (
                            f"已先斩后奏：{device_id} 参数由（{_fmt_inputs(cleaned)}）回退到设计基线（{_fmt_inputs(revert)}），"
                            f"毛电回到 {restored['gross_mw']} MW（原运行值 {before['gross_mw']} MW），事后补报。"
                        ),
                    })
                    applied["device"]["auto_reverted_to"] = revert
                    applied["device"]["baseline_source"] = BASELINE_SOURCE
                    applied["device"]["gross_restored_mw"] = restored["gross_mw"]
                else:
                    autonomous.append({
                        "action": "装置参数回退失败",
                        "detail": f"{device_id} 自动回退失败，参数仍为 {cleaned}，请立即人工处理。",
                    })
            elif worst_deviation >= FIRST_DEVIATION - DEVIATION_EPS:
                revert = {key: baseline[key] for key in cleaned if key in baseline and key in ("te", "ti", "ne") and not _same_value(key, cleaned[key], baseline[key])}
                findings.append({
                    "severity": "warn",
                    "title": f"装置 {device_id} 参数异常偏离",
                    "detail": f"{worst_key} 相对设计基线偏离 {worst_deviation * 100:.0f}%，毛电 {before['gross_mw']} → {after['gross_mw']} MW，已超出第一阈值。",
                    "suggestion": f"方案：将 {device_id} 的 {worst_key} 回调到设计基线（{_fmt_inputs(revert)}）；等待人类批准后执行。",
                })
                if suggested is None:
                    suggested = {
                        "type": "revert_device", "device_id": device_id, "changes": revert,
                        "observed": {key: cleaned[key] for key in revert},
                        "baseline_source": BASELINE_SOURCE,
                        "label": f"批准回退 {device_id} 到设计基线",
                    }
            else:
                findings.append({
                    "severity": "info",
                    "title": f"装置 {device_id} 参数小幅变化",
                    "detail": f"新输入 {cleaned}，毛电 {before['gross_mw']} → {after['gross_mw']} MW，未越过阈值。",
                    "suggestion": "继续观察。",
                })
    load_block = payload.get("load")
    if isinstance(load_block, dict):
        station_id = str(load_block.get("station") or payload.get("station") or "")
        try:
            multiplier = float(load_block.get("multiplier", 1.0))
        except (TypeError, ValueError) as exc:
            raise ValueError("load.multiplier 必须是数字") from exc
        duration = _safe_duration(load_block.get("duration_seconds"), 20.0)
        station = station_by_id(station_id)
        shed_seconds = duration
        magnitude = min(0.95, max(0.05, multiplier - 1.0)) if multiplier > 1.0 else None
        if magnitude is None:
            findings.append({"severity": "info", "title": "负荷倍率未超过 1，无需动作", "detail": f"{station.city} multiplier={multiplier}", "suggestion": "无。"})
        else:
            event = InjectedEvent(uuid4().hex, "load_surge", station_id, None, now, duration, magnitude)
            try:
                runtime.upsert(event)
            except ValueError as exc:
                findings.append({"severity": "warn", "title": "负荷事件被拒绝", "detail": str(exc), "suggestion": "等待现有事件结束后重试。"})
            else:
                applied["load"] = {"station": station_id, "multiplier": multiplier, "duration_seconds": duration}
                if multiplier >= 1.5:
                    findings.append({
                        "severity": "critical",
                        "title": f"{station.city} 城市负荷突增 {multiplier:g} 倍",
                        "detail": f"负荷倍率达到第二阈值（≥1.5），持续 {duration:g} 秒，可能直接造成大面积缺口。",
                        "suggestion": f"立即对 {station.city} 切负荷 {int(AUTO_SHED_RATIO * 100)}%，随后人工复核。",
                    })
                    ratio = runtime.set_auto_shed(station_id, AUTO_SHED_RATIO, shed_seconds)
                    autonomous.append({
                        "action": "自动切负荷",
                        "detail": f"已先斩后奏：{station.city} 自动切负荷 {int(ratio * 100)}%，{shed_seconds:g} 秒后随异常结束自动恢复负荷，事后补报。",
                    })
                elif multiplier >= 1.2:
                    findings.append({
                        "severity": "warn",
                        "title": f"{station.city} 城市负荷异常上升 {multiplier:g} 倍",
                        "detail": f"超过第一阈值（≥1.2），持续 {duration:g} 秒，预计出现缺口。",
                        "suggestion": f"方案：对 {station.city} 切负荷 20%（持续 {duration:g} 秒），或调用储能顶缺口；等待人类批准后执行。",
                    })
                    if suggested is None:
                        suggested = {
                            "type": "auto_shed", "station_id": station_id, "ratio": 0.20,
                            "duration_seconds": duration, "expires_at": now + duration,
                            "label": f"批准对 {station.city} 切负荷 20%",
                        }
                else:
                    findings.append({"severity": "info", "title": f"{station.city} 负荷小幅上升 {multiplier:g} 倍", "detail": "未越过阈值。", "suggestion": "继续观察。"})
    line_block = payload.get("line")
    if isinstance(line_block, dict):
        station_id = str(line_block.get("station") or payload.get("station") or "")
        try:
            derate = float(line_block.get("derate", line_block.get("magnitude", 0.2)))
        except (TypeError, ValueError) as exc:
            raise ValueError("line.derate 必须是数字") from exc
        duration = _safe_duration(line_block.get("duration_seconds"), 20.0)
        station = station_by_id(station_id)
        if not 0.05 <= derate <= 0.95:
            raise ValueError("line.derate 须在 0.05–0.95 之间")
        event = InjectedEvent(uuid4().hex, "line_limit", station_id, None, now, duration, derate)
        try:
            runtime.upsert(event)
        except ValueError as exc:
            findings.append({"severity": "warn", "title": "线路事件被拒绝", "detail": str(exc), "suggestion": "等待现有事件结束后重试。"})
        else:
            shed_seconds = duration
            applied["line"] = {"station": station_id, "derate": derate, "duration_seconds": duration}
            if derate >= 0.5:
                findings.append({
                    "severity": "critical", "title": f"{station.city} 线路出力被限制 {derate * 100:.0f}%",
                    "detail": "线路降额达到第二阈值（≥50%），该站出力可能被大幅削减。",
                    "suggestion": f"建议立即对 {station.city} 切负荷 {int(AUTO_SHED_RATIO * 100)}% 并隔离受阻通道。",
                })
                ratio = runtime.set_auto_shed(station_id, AUTO_SHED_RATIO, shed_seconds)
                autonomous.append({"action": "自动切负荷", "detail": f"已先斩后奏：{station.city} 自动切负荷 {int(ratio * 100)}%，{shed_seconds:g} 秒后随异常结束自动恢复负荷，事后补报。"})
            elif derate >= 0.2:
                findings.append({
                    "severity": "warn", "title": f"{station.city} 线路出力受限 {derate * 100:.0f}%",
                    "detail": "超过第一阈值（≥20%），可能影响该站外送。",
                    "suggestion": f"方案：对 {station.city} 切负荷 15%（持续 {duration:g} 秒）或降低该站出力；等待人类批准后执行。",
                })
                if suggested is None:
                    suggested = {
                        "type": "auto_shed", "station_id": station_id, "ratio": 0.15,
                        "duration_seconds": duration, "expires_at": now + duration,
                        "label": f"批准对 {station.city} 切负荷 15%",
                    }
            else:
                findings.append({"severity": "info", "title": f"{station.city} 线路小幅降额 {derate * 100:.0f}%", "detail": "未越过阈值。", "suggestion": "继续观察。"})
    storage_block = payload.get("storage")
    if isinstance(storage_block, dict):
        station_id = str(storage_block.get("station") or payload.get("station") or "")
        duration = _safe_duration(storage_block.get("duration_seconds"), 20.0)
        station = station_by_id(station_id)
        try:
            runtime.upsert(InjectedEvent(uuid4().hex, "storage_fault", station_id, None, now, duration, 0.5))
        except ValueError as exc:
            findings.append({"severity": "warn", "title": "储能事件被拒绝", "detail": str(exc), "suggestion": "等待现有事件结束后重试。"})
        else:
            applied["storage"] = {"station": station_id, "duration_seconds": duration}
            findings.append({
                "severity": "warn", "title": f"{station.city} 储能退出运行",
                "detail": "储能不可用，缺口只能由上级电网与相邻站支援。",
                "suggestion": f"方案：对 {station.city} 切负荷 15%（持续 {duration:g} 秒）以弥补储能退出期间的缺口；等待人类批准后执行。",
            })
            if suggested is None:
                # 以前这里只给 finding 不给方案，界面没有批准按钮；现在给一个可执行的预切负荷方案
                suggested = {
                    "type": "auto_shed", "station_id": station_id, "ratio": 0.15,
                    "duration_seconds": duration, "expires_at": now + duration,
                    "label": f"批准对 {station.city} 预切负荷 15%（储能退出 {duration:g} 秒）",
                }
    fuel_block = payload.get("fuel_interrupt")
    if isinstance(fuel_block, dict):
        station_id = str(fuel_block.get("station") or payload.get("station") or "")
        duration = _safe_duration(fuel_block.get("duration_seconds"), 20.0)
        station = station_by_id(station_id)
        try:
            runtime.upsert(InjectedEvent(uuid4().hex, "fuel_interrupt", station_id, None, now, duration, 0.8))
        except ValueError as exc:
            findings.append({"severity": "warn", "title": "燃料事件被拒绝", "detail": str(exc), "suggestion": "等待现有事件结束后重试。"})
        else:
            applied["fuel_interrupt"] = {"station": station_id, "duration_seconds": duration}
            findings.append({
                "severity": "warn", "title": f"{station.city} 燃料供应中断",
                "detail": f"该站聚变装置出力降至 20%，持续 {duration:g} 秒，可能出现净出力缺口。",
                "suggestion": f"方案：对 {station.city} 切负荷 15%（持续 {duration:g} 秒）并调用储能顶缺口；等待人类批准后执行。",
            })
            if suggested is None:
                suggested = {
                    "type": "auto_shed", "station_id": station_id, "ratio": 0.15,
                    "duration_seconds": duration, "expires_at": now + duration,
                    "label": f"批准对 {station.city} 切负荷 15%（燃料中断 {duration:g} 秒）",
                }
    if not applied and not findings:
        raise ValueError("未识别的字段；支持 device / load / line / storage / fuel_interrupt")

    time.sleep(0.8)  # 让能源循环至少推进一拍，带着实测站级越限一起汇报
    snapshot = runtime.snapshot()
    by_id = {row["id"]: row for row in snapshot.get("stations", [])}
    for station_id in {value.get("station") for value in applied.values() if isinstance(value, dict) and value.get("station")}:
        row = by_id.get(station_id)
        if not row:
            continue
        if row["level"] >= 2:
            findings.append({
                "severity": "critical", "title": f"{row['city']} 站级升到二级紧急",
                "detail": f"缺口 {row['shortfall_mw']:.2f} MW，SOC {row['soc'] * 100:.0f}%。",
                "suggestion": "建议执行二级响应：切负荷 30%、储能最大放电、升级通知。",
            })
            if station_id not in runtime.auto_shed_state():
                ratio = runtime.set_auto_shed(station_id, AUTO_SHED_RATIO, shed_seconds)
                autonomous.append({"action": "自动切负荷", "detail": f"已先斩后奏：{row['city']} 自动切负荷 {int(ratio * 100)}%，{shed_seconds:g} 秒后随异常结束自动恢复负荷，事后补报。"})
        elif row["level"] == 1:
            findings.append({
                "severity": "warn", "title": f"{row['city']} 站级升到一级告警",
                "detail": f"缺口 {row['shortfall_mw']:.2f} MW，SOC {row['soc'] * 100:.0f}%。",
                "suggestion": f"方案：对 {row['city']} 切负荷 15%（持续 {shed_seconds:g} 秒）并启用储能顶缺口；等待人类批准后执行。",
            })
            if suggested is None and station_id not in runtime.auto_shed_state():
                suggested = {
                    "type": "auto_shed", "station_id": station_id, "ratio": 0.15,
                    "duration_seconds": shed_seconds, "expires_at": now + shed_seconds,
                    "label": f"批准对 {row['city']} 切负荷 15%",
                }
    has_critical = any(item["severity"] == "critical" for item in findings)
    threshold = "second" if has_critical else "first" if any(item["severity"] == "warn" for item in findings) else "none"
    if has_critical:
        suggested = None  # 二级阈值已经先斩后奏，不再重复征求批准
    title = next((item["title"] for item in findings if item["severity"] == "critical"), None) or next((item["title"] for item in findings if item["severity"] == "warn"), None) or "参数变化未越过阈值"
    advisory = {
        "id": uuid4().hex,
        "created_at": utc_timestamp(),
        "time_seconds": max(0.0, round(now - runtime.started_at(), 2)) if runtime.started_at() else 0.0,
        "payload": payload,
        "findings": findings,
        "autonomous": autonomous,
        "applied": applied,
        "threshold": threshold,
        "headline": title,
        "suggested_action": suggested,
        "resolution": None,
        "resolution_note": "",
        "message": ("检测到异常参数，Agent 主动汇报：" if threshold != "none" else "检测到参数变化：") + title,
    }
    with _lock:
        _advisories.append(advisory)
        del _advisories[:-20]
    device_id = (applied.get("device") or {}).get("id") if isinstance(applied.get("device"), dict) else None
    station_id = next((value.get("station") for value in applied.values() if isinstance(value, dict) and value.get("station")), None)
    runtime.note_agent_event(advisory["message"], device_id=device_id, station_id=station_id, severity="alarm" if has_critical else "warn" if threshold == "first" else "info")
    for item in autonomous:
        runtime.note_agent_event(item["detail"], device_id=device_id, station_id=station_id, severity="alarm")
    return advisory


def approve_advisory(advisory_id: str) -> dict:
    """第一级异常：人类批准 Agent 给出的方案后真正执行。"""

    with _lock:
        item = next((row for row in _advisories if row["id"] == advisory_id), None)
        if item is None:
            raise KeyError("没有对应的异常上报")
        if item.get("resolution"):
            raise ValueError("该异常方案已经处理过")
        action = dict(item.get("suggested_action") or {})
    if not action:
        raise ValueError("该异常没有等待批准的可执行方案")
    if action.get("expires_at") is not None and time.monotonic() > float(action["expires_at"]):
        with _lock:
            item["resolution"] = "expired"
            item["resolution_note"] = "异常已结束，该方案已失效，未执行任何动作。"
            result = dict(item)
        raise ValueError("该异常已结束，方案已失效，未执行任何动作")
    if action["type"] == "revert_device":
        current_inputs = _read_device(action["device_id"])["inputs"]
        observed = action.get("observed") or {}

        def _same_value(key: str, left, right) -> bool:
            if key == "fuel":
                return str(left) == str(right)
            try:
                return abs(float(left) - float(right)) < 1e-6
            except (TypeError, ValueError):
                return False

        if any(not _same_value(key, current_inputs.get(key), value) for key, value in observed.items()):
            with _lock:
                item["resolution"] = "superseded"
                item["resolution_note"] = "装置参数已被其他操作修改，本方案不再适用，未执行任何动作。"
            raise ValueError("装置参数已被其他操作修改，该方案不再适用")
        if all(_same_value(key, current_inputs.get(key), value) for key, value in action["changes"].items()):
            with _lock:
                item["resolution"] = "approved"
                item["resolution_note"] = "当前参数已回到基线，无需重复回退。"
            return {"status": "approved", "message": item["resolution_note"], "advisory": dict(item)}
        before = _read_device(action["device_id"])["gross_mw"]
        snapshot = patch_device_inputs(action["device_id"], action["changes"])
        after = round(snapshot["outputs"]["gross_electric_mwe"], 4)
        message = (
            f"已按人类批准回退 {action['device_id']} 参数（{_fmt_inputs(action['changes'])}），"
            f"毛电 {before} → {after} MW。"
        )
    elif action["type"] == "auto_shed":
        city = station_by_id(action["station_id"]).city
        expires_at = action.get("expires_at")
        remaining = (
            max(1.0, round(float(expires_at) - time.monotonic(), 2))
            if expires_at is not None else float(action["duration_seconds"])
        )
        ratio = runtime.set_auto_shed(action["station_id"], action["ratio"], remaining)
        message = (
            f"已按人类批准对 {city} 切负荷 {int(ratio * 100)}%，"
            f"{remaining:g} 秒后随原异常结束自动恢复负荷。"
        )
    else:
        raise ValueError(f"未知方案类型 {action['type']}")
    with _lock:
        item["resolution"] = "approved"
        item["resolution_note"] = message
        result = dict(item)
    runtime.note_agent_event(message, severity="ok")
    return {"status": "approved", "message": message, "advisory": result}


def dismiss_advisory(advisory_id: str) -> dict:
    """第一级异常：人类选择不执行 Agent 方案。"""

    with _lock:
        item = next((row for row in _advisories if row["id"] == advisory_id), None)
        if item is None:
            raise KeyError("没有对应的异常上报")
        if item.get("resolution"):
            raise ValueError("该异常方案已经处理过")
        item["resolution"] = "dismissed"
        item["resolution_note"] = "人类已忽略该方案，未执行任何动作。"
        result = dict(item)
    return {"status": "dismissed", "message": result["resolution_note"], "advisory": result}


def reset_demo() -> dict:
    """演示归零：清空事件/自动切负荷/运行态，停止并复位装置脉冲状态机，装置参数回设计基线，清空待批准需求与异常上报。"""

    global _pending, _last_result, _seen_shed
    restored, pulses_stopped = digital_twin.reset_device_states()
    with digital_twin.state_lock:
        active_demo_runs = sorted({
            state.demo_run_id for state in digital_twin.states.values()
            if getattr(state, "demo_run_id", None)
        })
    runtime.reset_demo()
    with _lock:
        _pending = None
        _last_result = None
        _advisories.clear()
        _seen_shed = {}
    message = "演示状态已归零：事件、自动切负荷、待批准需求与异常上报已清空，装置脉冲已停止、参数回设计基线，SOC 回 0.9。"
    warnings: list[str] = []
    if active_demo_runs:
        warnings.append(
            "检测到全系统演示仍处于运行态（demo_run_id 未清除）：能源归零已直接停止装置脉冲，"
            "但不会结束总演示会话；请避免把“能源归零”与总演示交叉操作，必要时先结束总演示。"
        )
        message += " 注意：总演示仍在运行，见返回 warnings。"
    runtime.note_agent_event(message, severity="info")
    return {
        "status": "reset",
        "message": message,
        "devices": restored,
        "pulses_stopped": pulses_stopped,
        "warnings": warnings,
    }


# —— 分层 Agent 状态 ——

def agent_state() -> dict:
    snapshot = runtime.snapshot()
    stations = snapshot.get("stations", [])
    level_by_station = {row["id"]: row["level"] for row in stations}
    devices = _all_devices()
    with _lock:
        wall_now = time.monotonic()
        for row in _advisories:
            action = row.get("suggested_action") or {}
            if not row.get("resolution") and action.get("expires_at") is not None and wall_now > float(action["expires_at"]):
                row["resolution"] = "expired"
                row["resolution_note"] = "异常已结束，该方案已失效，未执行任何动作。"
        pending = dict(_pending) if _pending else None
        last_result = dict(_last_result) if _last_result else None
        advisories = [dict(item) for item in _advisories[-5:]]
    children = []
    type_meta = [
        ("tokamak", "托卡马克装置 Agent", "监视 毛电 / 等离子体阶段 / te·ti·ne 偏离"),
        ("stellarator", "仿星器装置 Agent", "监视 毛电 / 稳态运行参数 / te·ti·ne 偏离"),
        ("frc", "场反位形装置 Agent", "监视 毛电 / 稳态运行参数 / te·ti·ne 偏离"),
    ]
    for device_type, name, note in type_meta:
        ids = [item["id"] for item in devices if item["type"] == device_type]
        stations_of_type = [s.id for s in STATIONS if any(dev in ids for dev in s.devices)]
        worst = max([level_by_station.get(sid, 0) for sid in stations_of_type] or [0])
        gross = round(sum(item["gross_mw"] for item in devices if item["type"] == device_type), 3)
        children.append({
            "id": device_type, "name": name, "note": note, "devices": ids,
            "status": "alert" if worst >= 2 else "warn" if worst == 1 else "normal",
            "metric": f"毛电 {gross:.2f} MW",
        })
    fault_events = runtime.active_events(time.monotonic())
    storage_fault = any(event.kind == "storage_fault" for event in fault_events)
    min_soc = min([row["soc"] for row in stations] or [1.0])
    children.append({
        "id": "storage", "name": "储能子 Agent", "note": "监视 SOC / 储能可用性 / 回充",
        "status": "alert" if storage_fault and min_soc < 0.15 else "warn" if storage_fault or min_soc < 0.15 else "normal",
        "metric": f"最低 SOC {min_soc * 100:.0f}%" + (" · 故障" if storage_fault else ""),
    })
    freq_level = int(snapshot.get("frequency", {}).get("level", 0))
    max_level = int(snapshot.get("totals", {}).get("max_level", 0))
    children.append({
        "id": "grid", "name": "频率与网架 Agent", "note": "监视 频率 / RoCoF / 线路负载率",
        "status": "alert" if freq_level >= 2 or max_level >= 2 else "warn" if freq_level == 1 or max_level == 1 else "normal",
        "metric": f"频率 {snapshot.get('frequency', {}).get('hz', 50.0):.2f} Hz · 最高等级 {max_level}",
    })
    any_alert = any(item["status"] == "alert" for item in children)
    any_warn = any(item["status"] == "warn" for item in children)
    if any_alert:
        status = "alert"
    elif pending is not None:
        status = "busy"
    elif any_warn:
        status = "warn"
    else:
        status = "normal"
    recent = runtime.recent_events(1)
    alert_names = [item["name"] for item in children if item["status"] == "alert"]
    warn_names = [item["name"] for item in children if item["status"] == "warn"]
    shed = runtime.auto_shed_state()
    shed_text = "、".join(
        f"{station_by_id(sid).city} 切负荷 {int(ratio * 100)}%"
        for sid, ratio in shed.items() if any(s.id == sid for s in STATIONS)
    )
    if pending is not None:
        utterance = f"已收到决策层需求并提出 {len(pending['options'])} 个方案，正等待批准（推荐方案 {pending['recommended']}）。"
    elif any_alert:
        utterance = f"检测到告警：{'、'.join(alert_names)} 状态异常，已主动上报并按二级阈值处置，请复核。"
    elif shed_text:
        utterance = f"已先斩后奏：{shed_text}，异常结束后自动恢复负荷。"
    elif any_warn:
        utterance = f"检测到注意项：{'、'.join(warn_names)}，已上报等待人类确认。"
    else:
        utterance = "全网红线监视中，暂无需人类决策的事项。"
    return {
        "thresholds": THRESHOLDS,
        "baseline_source": BASELINE_SOURCE,
        "health": runtime.health(),
        "pending": pending,
        "last_result": last_result,
        "advisories": advisories,
        "auto_shed": runtime.auto_shed_state(),
        "stations": stations,
        "devices": devices,
        "agents": {
            "coordinator": {
                "name": "能源统筹 Agent", "role": "统筹 · 协调 · 向人类汇报",
                "status": status, "utterance": utterance,
            },
            "children": children,
        },
    }