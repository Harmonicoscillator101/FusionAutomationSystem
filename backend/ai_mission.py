"""Single-process demonstration proposals and decisions; no hardware control."""
from copy import deepcopy
from hashlib import sha256
from time import monotonic
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from . import digital_twin as twin
from .energy.sites import network_snapshot, select_stations
from .plasma import PlasmaInputs, calculate_outputs, equilibrium_volumes

router = APIRouter(prefix="/api/ai-mission")
tasks: dict[str, dict] = {}
TASK_TTL_SECONDS = 300
MAX_TASKS = 200
NOTICE = "演示审批记录在服务重启后清空。模型估算与输入检查仅供演示。"


class TaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scope: Literal["device", "grid"]
    action: Literal["set_inputs", "start_pulse", "stop_pulse", "dispatch"]
    task_text: Annotated[str, Field(min_length=1, max_length=1000)]
    device_id: str | None = None
    expected_revision: Annotated[int, Field(ge=0)] | None = None
    target_inputs: dict | None = None
    stations: Annotated[int, Field(ge=5, le=10)] | None = None
    target_net_mw: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None

    @model_validator(mode="after")
    def consistent_scope(self):
        if not self.task_text.strip():
            raise ValueError("请填写需求说明。")
        if self.scope == "grid":
            if self.action != "dispatch" or self.target_net_mw is None:
                raise ValueError("电网任务需要 dispatch 动作和目标净功率。")
            if self.device_id is not None or self.target_inputs is not None or self.expected_revision is not None:
                raise ValueError("电网任务不能夹带单装置操作。")
        else:
            if not self.device_id or self.action == "dispatch" or self.target_net_mw is not None or self.stations is not None:
                raise ValueError("装置任务需要装置 ID 和适用的装置动作。")
            if self.action == "set_inputs" and not self.target_inputs:
                raise ValueError("改参任务需要目标参数。")
            if self.action != "set_inputs" and self.target_inputs is not None:
                raise ValueError("脉冲命令不能夹带参数修改。")
        return self


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["approve", "reject"]
    plan_id: str | None = None
    note: Annotated[str, Field(max_length=1000)] = ""

    @model_validator(mode="after")
    def reject_whole_task(self):
        if self.action == "reject" and self.plan_id is not None:
            raise ValueError("驳回针对整项任务，请勿指定方案。")
        return self


def public(task):
    return deepcopy({key: value for key, value in task.items() if not key.startswith("_")})


def get_task(task_id):
    task = tasks.get(task_id)
    if task is None:
        raise HTTPException(404, "任务不存在或服务已重启，请重新生成方案。")
    return task


def record(task, kind, title, detail, snapshot=None):
    task["events"].append({
        "id": str(uuid4()), "at": twin.utc_timestamp(), "kind": kind,
        "title": title, "detail": detail, "snapshot": deepcopy(snapshot),
    })


def device_frame(device, now):
    # Observing a pulse can accumulate integration samples. Preview a copy so
    # generating candidates cannot alter even that part of the live model.
    return twin.telemetry_device(device, deepcopy(twin.current_state(device)), now, twin.utc_timestamp())


def fingerprint(frame):
    return (frame["revision"], frame["inputs"], frame["phase"],
            frame.get("demo", {}).get("run_id"), frame.get("demo", {}).get("fault", False))


def execution_block(action, frame, inputs=None):
    if frame.get("demo", {}).get("fault"):
        return "装置处于演示保护锁定，AI 审批不能解除保护或继续改参。"
    pulse = frame.get("pulse")
    if action in ("start_pulse", "stop_pulse"):
        if frame["device"]["type"] != "tokamak":
            return "当前模型只有托卡马克支持脉冲启停。"
        if frame.get("demo", {}).get("run_id"):
            return "全系统演示正在控制此装置脉冲，请在首页结束演示后重新评估。"
        key = "can_start" if action == "start_pulse" else "can_stop"
        if not pulse or not pulse[key]:
            return "当前脉冲阶段不允许此操作，请等待合适阶段后重新生成方案。"
    if action == "set_inputs" and inputs and inputs["fuel"] != frame["inputs"]["fuel"]:
        if frame["phase"] in ("ramp_up", "flat_top", "ramp_down"):
            return "等离子体脉冲尚未结束，暂不能更换燃料。"
    return ""


def device_plans(request, frame):
    base = frame["inputs"]
    notes = [
        "仅校验模型输入范围与当前操作条件，未评估真实装置的稳定性、壁面负荷或工程安全。",
        "功率预览按候选设定工况估算；托卡马克即时输出还取决于脉冲阶段。",
    ]
    if request.action == "set_inputs":
        try:
            target = PlasmaInputs.model_validate(base | request.target_inputs).model_dump()
        except ValidationError as error:
            raise twin.input_validation_error(error, "target_inputs") from error
        if target == base:
            candidates = [("hold", "保持当前设定", "目标与当前设定相同，批准后仅记录决定，不发送改参。", target)]
        else:
            candidates = [("target", "按目标调整", "一次应用全部目标设定。", target)]
        if target != base and target["fuel"] == base["fuel"]:
            midpoint = {key: (base[key] + target[key]) / 2 for key in ("te", "ti", "ne")}
            candidates.append(("gradual", "渐进调整", "本次仅走到当前值与目标值的中点；未完成全部目标。", {**midpoint, "fuel": base["fuel"]}))
        if target != base:
            candidates.append(("hold", "保持当前设定", "不修改装置，保留观察窗口；不会完成新的调参目标。", base.copy()))
        plans = []
        for plan_id, name, description, inputs in candidates:
            block = execution_block(request.action, frame, inputs)
            plans.append({
                "id": plan_id, "name": name, "description": description, "inputs": inputs,
                "preview": calculate_outputs(PlasmaInputs.model_validate(inputs), equilibrium_volumes(frame["device"]["model"])),
                "risk_notes": notes + ([block] if block else []),
                "executable": not block, "execution_reason": block or "符合本演示接口的输入与阶段要求，仍须人工批准。",
            })
        if target == base:
            return plans, "hold" if plans[0]["executable"] else None, "目标已与当前设定一致，无需修改。"
        preferred = next((p for p in plans if p["id"] == "gradual" and p["executable"]), None)
        preferred = preferred or next((p for p in plans if p["id"] == "target" and p["executable"]), None)
        reason = ("按较小参数改动幅度建议渐进调整；不代表物理风险最低，也不保证达到供能目标。"
                  if preferred and preferred["id"] == "gradual" else
                  "按明确填写的目标设定建议目标方案；该建议不是安全认证。" if preferred else
                  "目标操作当前不可执行，请查看各方案限制；不把保持现状当作完成目标。")
        return plans, preferred["id"] if preferred else None, reason
    block = execution_block(request.action, frame)
    start = request.action == "start_pulse"
    plan = {
        "id": "pulse", "name": "启动装置脉冲" if start else "进入降功率阶段",
        "description": "沿用数字孪生已有脉冲时序。" if start else "沿用已有停止接口，逐步降功率，不是立即归零。",
        "inputs": None, "preview": None, "risk_notes": notes + ([block] if block else []),
        "executable": not block, "execution_reason": block or "当前演示阶段允许操作，仍须人工批准。",
    }
    return [plan], "pulse" if not block else None, "此动作只有一个适用执行方案，不生成虚构备选。"


def grid_plans(request, now):
    # Use the network module's own station mapping and net power calculation.
    # Evaluate every scenario from the same copied device frames.
    stations = select_stations(request.stations or 5)
    ids = dict.fromkeys(key for station in stations for key in station.devices)
    frames = [device_frame(twin.get_ready_device(key), now) for key in ids]
    gross = {frame["device"]["id"]: frame["outputs"]["gross_electric_mwe"] for frame in frames}
    network = network_snapshot(gross, stations)
    net = network["totals"]["net_mw"]
    target = request.target_net_mw
    baseline = {
        "devices": frames, "network": network, "target_net_mw": target,
        "delta_net_mw": round(target - net, 3),
    }
    steady = {frame["device"]["id"]: gross[frame["device"]["id"]]
              for frame in frames if frame["device"]["type"] != "tokamak"}
    steady_net = network_snapshot(steady, stations)["totals"]["net_mw"]
    largest = max(network["stations"], key=lambda row: row["net_mw"])
    loss_case = (f"假设当下出力最大的{largest['name']}暂不供电，其他电站出力保持不变。"
                 if net else "目前没有上网出力，无法区分单站退出的影响。")
    scenarios = (
        ("distributed", "全网当前出力", "汇总各站此刻的上网功率，作为多站协同供电的参考。", net),
        ("steady", "仅计稳态装置", "仅计入仿星器和场反位形装置，查看不依赖脉冲供电时的差额。", steady_net),
        ("reserve", "单站退出情景", loss_case, round(net - largest["net_mw"], 3)),
    )
    plans = [{
        "id": key, "name": name, "description": description, "inputs": None,
        "preview": {"net_mw": power, "delta_net_mw": round(target - power, 3)},
        "risk_notes": ["仅按当前快照比较，未计入储能、备用容量、后续脉冲变化和电网约束。"],
        "executable": False, "execution_reason": "尚无电网调度下发接口，不能批准执行。",
    } for key, name, description, power in scenarios]
    reason = "以下为同一时刻的供电情景对比，未求解调度可行性，不推荐或下发调度指令。"
    return baseline, plans, None, reason


@router.post("/tasks", status_code=201)
def create_task(request: TaskRequest):
    with twin.state_lock:
        if len(tasks) >= MAX_TASKS:
            raise HTTPException(409, "本进程已保存 200 条任务，请导出记录后重启演示服务。")
        now = monotonic()
        if request.scope == "device":
            device = twin.get_ready_device(request.device_id)
            baseline = device_frame(device, now)
            if request.expected_revision is not None and baseline["revision"] != request.expected_revision:
                raise HTTPException(409, "装置设定已经更新，请重新读取并核对目标参数。")
            plans, recommended, reason = device_plans(request, baseline)
        else:
            baseline, plans, recommended, reason = grid_plans(request, now)
        task = {
            "id": str(uuid4()), "created_at": twin.utc_timestamp(), "_created_monotonic": now,
            "status": "awaiting_approval" if any(p["executable"] for p in plans) else "blocked",
            "scope": request.scope, "action": request.action, "task_text": request.task_text.strip(),
            "device_id": request.device_id, "baseline": baseline, "plans": plans,
            "recommended_plan_id": recommended, "recommendation_reason": reason,
            "events": [], "execution": None, "decision": None,
        }
        record(task, "preview", "方案已生成，尚未执行", reason, baseline)
        tasks[task["id"]] = task
        return public(task)


@router.get("/tasks")
def list_tasks(request: Request, response: Response):
    with twin.state_lock:
        # Every task mutation appends an event. Unchanged polls can skip
        # copying and serializing the full set of model snapshots.
        events = "".join(task["events"][-1]["id"] for task in tasks.values())
        etag = '"' + sha256(events.encode()).hexdigest() + '"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag})
        response.headers["ETag"] = etag
        return {"tasks": [public(task) for task in reversed(list(tasks.values()))], "notice": NOTICE}


@router.get("/tasks/{task_id}")
def read_task(task_id: str):
    with twin.state_lock:
        return public(get_task(task_id))


def invalidate(task, status, message, frame=None):
    task["status"] = status
    record(task, status, "未执行：需要重新评估", message, frame)
    raise HTTPException(409, message)


@router.post("/tasks/{task_id}/decision")
def decide(task_id: str, decision: DecisionRequest):
    with twin.state_lock:
        task = get_task(task_id)
        previous = task["decision"]
        if previous:
            same = previous["action"] == decision.action and (
                decision.action == "reject" or previous["plan_id"] == decision.plan_id)
            if same and task["status"] in ("executed", "rejected"):
                return public(task)
            raise HTTPException(409, "此任务已有人工决定，请查看记录或新建任务。")
        if task["status"] not in ("awaiting_approval", "blocked"):
            raise HTTPException(409, "方案已失效或执行失败，请基于最新状态重新生成。")
        if decision.action == "reject":
            task["decision"] = decision.model_dump() | {"at": twin.utc_timestamp()}
            task["status"] = "rejected"
            record(task, "rejected", "人类驳回方案", decision.note or "未执行任何装置操作。")
            return public(task)
        plan = next((p for p in task["plans"] if p["id"] == decision.plan_id), None)
        if plan is None:
            raise HTTPException(422, "请从当前任务中选择有效方案。")
        if task["scope"] == "grid":
            raise HTTPException(409, "电网调度执行接口未接通，不能批准下发；请保留草稿或驳回。")
        if task["status"] == "blocked" or not plan["executable"]:
            raise HTTPException(409, plan["execution_reason"] if not plan["executable"] else "任务已被阻止，请重新评估。")
        now = monotonic()
        device = twin.get_ready_device(task["device_id"])
        before = device_frame(device, now)
        if fingerprint(before) != fingerprint(task["baseline"]) or now - task["_created_monotonic"] > TASK_TTL_SECONDS:
            invalidate(task, "stale", "装置工况版本、阶段或运行上下文已变化，或方案超过五分钟；请重新生成。", before)
        block = execution_block(task["action"], before, plan["inputs"])
        if block:
            invalidate(task, "blocked", block, before)
        task["decision"] = decision.model_dump() | {"at": twin.utc_timestamp()}
        record(task, "approved", "人类批准方案", decision.note or plan["name"], before)
        endpoint = f"/api/digital-twin/devices/{task['device_id']}"
        method = "PATCH" if task["action"] == "set_inputs" else "POST"
        noop = False
        try:
            if task["action"] == "set_inputs":
                endpoint += "/inputs"
                noop = plan["inputs"] == before["inputs"]
                if not noop:
                    twin.update_inputs(task["device_id"], plan["inputs"])
            else:
                action = "start" if task["action"] == "start_pulse" else "stop"
                endpoint += f"/pulse/{action}"
                twin.command_pulse(task["device_id"], action)
            after = device_frame(device, monotonic())
        except HTTPException as error:
            task["status"] = "failed"
            record(task, "failed", "接口未完成执行", str(error.detail), before)
            raise
        except Exception:
            task["status"] = "failed"
            record(task, "failed", "执行结果需人工核对", "调用发生异常，请检查最新装置状态；不会自动重试。", before)
            raise HTTPException(500, "执行发生异常，请检查装置当前状态后重新评估。") from None
        summary = "保持当前设定，未发送改参。" if noop else "已应用到本地数字孪生；下方为执行前后采样，脉冲变化仍需跟踪。"
        task["execution"] = {"before": before, "after": after, "method": method, "endpoint": endpoint,
                             "noop": noop, "summary": summary}
        task["status"] = "executed"
        record(task, "executed", "执行结果已记录", summary, after)
        return public(task)
