"""电站网络的纯 payload 构建函数与 HTTP 路由。"""

from time import monotonic
from uuid import uuid4

from fastapi import APIRouter, Body, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from ..digital_twin import (
    DEVICES,
    current_state,
    device_metadata,
    snapshot,
    state_lock,
    utc_timestamp,
)
from .sites import STATIONS, network_snapshot, select_stations, station_label
from .runtime import snapshot as balance_snapshot
from . import runtime
from .events import DEFAULT_MAGNITUDE, InjectedEvent, summarize, validate
from . import grid, plan as plan_builder, agent


router = APIRouter(prefix="/api", tags=["energy"])


class InjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str
    station: str
    device: str | None = None
    duration_seconds: float = Field(default=20.0, ge=5.0, le=120.0)
    magnitude: float | None = None


def current_device_measurements() -> dict[str, dict]:
    """读取各装置的毛电功率与当前运行阶段。

    必须走 ``digital_twin.snapshot``：托卡马克的脉冲阶段、保护锁死与全系统
    演示故障只存在于这条路径上。阶段用于按运行状态扣减装置回环功率（厂用电），
    待机与爬升阶段的取电水平不同，这是装置“能量输入”接口在能源侧的落点。
    """

    with state_lock:
        result = {}
        now = monotonic()
        for device_id in DEVICES:
            device = device_metadata(device_id)
            state = current_state(device)
            payload = snapshot(device, state, now)
            phase = None
            pulse = payload.get("pulse")
            if isinstance(pulse, dict):
                phase = pulse.get("phase")
            result[device_id] = {
                "gross_mw": payload["outputs"]["gross_electric_mwe"],
                "phase": phase,
                "aux_mw": payload["outputs"].get("auxiliary_mw", 0.0),
            }
        return result


def current_device_gross_mw() -> dict[str, float]:
    """读取当前各装置的毛电功率（兼容旧调用方）。"""

    return {device_id: row["gross_mw"] for device_id, row in current_device_measurements().items()}


def current_device_phases() -> dict[str, str]:
    """读取当前各装置的运行阶段，未给出阶段（非脉冲装置）时不返回该键。"""

    return {device_id: row["phase"] for device_id, row in current_device_measurements().items() if row["phase"]}


def build_network_payload(
    count: int,
    device_gross_mw: dict[str, float],
    balance: dict | None = None,
    phases: dict[str, str] | None = None,
) -> dict:
    """构建稳定、可直接返回给前端的电站网络数据。

    ``balance`` 若给出，站点行的净出力与缺口一律取运行态缓存值。否则
    ``network`` 会按输入工况重算，和同一响应里的 ``balance`` 打架。
    """

    selected_stations = select_stations(count)
    network = network_snapshot(device_gross_mw, selected_stations, phases)
    if balance:
        rows = {row["id"]: row for row in balance.get("stations", [])}
        totals = {"gross_mw": 0.0, "net_mw": 0.0}
        for row in network["stations"]:
            live = rows.get(row["id"])
            if live is None:
                continue
            row["net_mw"] = live["net_mw"]
            row["shortfall_mw"] = live["shortfall_mw"]
            totals["net_mw"] += live["net_mw"]
        network["totals"]["net_mw"] = round(totals["net_mw"], 3)
    devices = [
        {
            "id": device_id,
            "gross_mw": round(device_gross_mw[device_id], 3),
            "phase": (phases or {}).get(device_id),
        }
        for device_id in DEVICES
        if device_id in device_gross_mw
    ]
    assigned = {device_id for station in STATIONS for device_id in station.devices}
    unassigned = [
        {
            "id": device_id,
            "gross_mw": round(device_gross_mw[device_id], 3),
            "phase": (phases or {}).get(device_id),
        }
        for device_id in DEVICES
        if device_id in device_gross_mw and device_id not in assigned
    ]
    return {
        "query": {"stations": count, "available": len(STATIONS)},
        "devices": devices,
        "unassigned_devices": unassigned,
        "network": network,
        "totals": network["totals"],
        "updated_at": utc_timestamp(),
    }


MAX_STATIONS = len(STATIONS)


@router.get("/network")
def network(stations: int = Query(5, ge=5, le=MAX_STATIONS)) -> dict:
    """返回指定数量电站的当前网络快照。"""

    balance = balance_snapshot()
    measurements = current_device_measurements()
    device_gross_mw = {device_id: row["gross_mw"] for device_id, row in measurements.items()}
    phases = {device_id: row["phase"] for device_id, row in measurements.items() if row["phase"]}
    payload = build_network_payload(stations, device_gross_mw, balance, phases)
    payload["balance"] = balance
    return payload


@router.get("/network/lines")
def network_lines() -> dict:
    """返回网架拓扑、潮流与各站受送电，供前端绘图。"""

    balance = balance_snapshot()
    nodes = balance["stations"]
    if not nodes:
        lines = [
            {
                "a": line.a, "b": line.b, "capacity_mw": line.capacity_mw,
                "from": line.a, "to": line.b, "flow_mw": 0.0,
                "magnitude_mw": 0.0, "loading": 0.0, "overloaded": False,
            }
            for line in grid.LINES
        ]
        pool = {"id": grid.POOL_ID, "x": grid.GEO[grid.POOL_ID][0], "y": grid.GEO[grid.POOL_ID][1], "support_mw": grid.POOL_SUPPORT_MW, "injection_mw": 0.0}
        return {
            "tick_seconds": balance["tick_seconds"],
            "solver": {"method": "dc-gauss-seidel", "iterations": 0, "converged": True, "residual_mw": 0.0, "loop_count": grid.loop_count()},
            "pool": pool, "nodes": [], "lines": lines,
            "totals": {"flow_mw": 0.0, "max_loading": 0.0, "overloaded_count": 0, "curtailed_mw": 0.0, "unmet_mw": 0.0},
        }
    line_data = grid.settle(
        grid.injections_from(
            {node["id"]: node["net_mw"] for node in nodes},
            {node["id"]: node["demand_mw"] for node in nodes},
        )
    )
    result_nodes = []
    for node in nodes:
        x, y = grid.GEO[node["id"]]
        result_nodes.append({key: node[key] for key in ("id", "name", "city", "level", "soc", "net_mw", "demand_mw", "import_mw", "export_mw", "unmet_mw")}
                            | {key: node.get(key) for key in ("gross_mw", "aux_mw", "phase")}
                            | {"x": x, "y": y})
    lines = line_data["lines"]
    return {
        "tick_seconds": balance["tick_seconds"],
        "solver": {
            "method": line_data["method"],
            "iterations": line_data["iterations"],
            "converged": line_data["converged"],
            "residual_mw": line_data["residual_mw"],
            "loop_count": line_data["loop_count"],
        },
        "pool": {"id": grid.POOL_ID, "x": grid.GEO[grid.POOL_ID][0], "y": grid.GEO[grid.POOL_ID][1], **line_data["pool"]},
        "nodes": result_nodes,
        "lines": lines,
        "totals": {
            "flow_mw": round(sum(line["magnitude_mw"] for line in lines), 3),
            "max_loading": max(line["loading"] for line in lines),
            "overloaded_count": sum(line["overloaded"] for line in lines),
            "curtailed_mw": line_data["curtailed_mw"],
            "unmet_mw": line_data["unmet_total_mw"],
        },
    }


@router.get("/network/stations")
def station_configs() -> list[dict]:
    """返回全部电站的静态配置。储能容量按当前档位折算，与运行态一致。"""

    hours = runtime.storage_profile()["hours"]
    return [
        {
            "id": station.id,
            "name": station.name,
            "city": station.city,
            "label": station_label(station),
            "net_fraction": station.net_fraction,
            "storage_power_mw": station.storage_power_mw,
            "storage_energy_mwh": round(station.storage_power_mw * hours, 4),
            "devices": list(station.devices),
        }
        for station in STATIONS
    ]


@router.post("/inject")
def inject_event(request: InjectRequest) -> dict:
    magnitude = (
        request.magnitude
        if request.magnitude is not None
        else DEFAULT_MAGNITUDE.get(request.kind, 0.5)
    )
    try:
        validate(request.station, request.device, request.kind, magnitude)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    started = monotonic()
    event = InjectedEvent(
        uuid4().hex,
        request.kind,
        request.station,
        request.device,
        started,
        request.duration_seconds,
        magnitude,
    )
    try:
        outcome = runtime.upsert(event)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {
        "id": event.id,
        "kind": event.kind,
        "station": event.station_id,
        "device": event.device_id,
        "duration_seconds": event.duration_seconds,
        "magnitude": event.magnitude,
        "expires_at_seconds": started + event.duration_seconds,
        "outcome": outcome,
    }


@router.get("/inject")
def injected_events() -> dict:
    now = monotonic()
    return {"events": summarize(runtime.active_events(now), now)}


@router.get("/energy/events")
def energy_events(limit: int = Query(20, ge=1, le=60)) -> dict:
    """能源侧最近事件（注入 + 站级告警升降），供其他页面/Mission 或外部脚本读取。"""

    now = monotonic()
    return {
        "events": runtime.recent_events(limit),
        "active": summarize(runtime.active_events(now), now),
        "demo": runtime.snapshot().get("demo"),
    }


class StorageProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: str


@router.get("/network/storage-profile")
def read_storage_profile() -> dict:
    """返回储能时长档位（30 分钟演示 / 2 小时工程）。"""

    return runtime.storage_profile()


@router.post("/network/storage-profile")
def update_storage_profile(request: StorageProfileRequest) -> dict:
    """切换储能时长档位；只改容量，不改 SOC 比例。"""

    try:
        return runtime.set_storage_profile(request.profile)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/plan")
def read_plan(stations: int = Query(MAX_STATIONS, ge=5, le=MAX_STATIONS)) -> dict:
    """返回事前 / 事中 / 事后三段式处置方案。"""

    balance = balance_snapshot()
    now = monotonic()
    events = summarize(runtime.active_events(now), now)
    payload = plan_builder.build_plan(balance, events)
    payload["generated_at"] = utc_timestamp()
    payload["stations"] = stations
    return payload


@router.get("/energy/agent")
def read_agent_state() -> dict:
    """分层 Agent 状态、待批准需求、最近异常上报、各装置参数与两级阈值说明。"""

    return agent.agent_state()


@router.post("/energy/request")
def create_energy_request(payload: dict = Body(...)) -> dict:
    """类型①：决策层主动提出调出力需求，Agent 调研后返回多个方案、推荐项与风险。"""

    try:
        return agent.create_request(payload)
    except agent.RequestConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except (ValueError, KeyError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/energy/request/{request_id}/approve")
def approve_energy_request(request_id: str, payload: dict = Body(...)) -> dict:
    """批准某个方案并真正调整装置参数，返回调参前后毛电。

    基线已变（提交需求后装置参数被别的操作改过）时返回 409，并且不会覆盖当前参数。
    """

    try:
        return agent.approve_request(request_id, str(payload.get("option_id", "B")))
    except agent.RequestConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/energy/reset-demo")
def reset_energy_demo() -> dict:
    """演示归零：清空事件 / 自动切负荷 / 待批准需求与异常上报，装置参数回默认基线，SOC 回 0.9。"""

    return agent.reset_demo()


@router.post("/energy/request/{request_id}/reject")
def reject_energy_request(request_id: str) -> dict:
    """否决待批准需求，不改装置参数。"""

    try:
        return agent.reject_request(request_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/energy/signal")
def submit_energy_signal(payload: dict = Body(...)) -> dict:
    """类型②：自由 JSON 异常参数入口；Agent 主动侦测越限并汇报，越过第二阈值时先斩后奏。"""

    try:
        return agent.submit_signal(payload)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"异常参数未被接受：{exc}") from exc


@router.post("/energy/advisory/{advisory_id}/approve")
def approve_energy_advisory(advisory_id: str) -> dict:
    """第一级异常：人类批准 Agent 的方案后执行。"""

    try:
        return agent.approve_advisory(advisory_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/energy/advisory/{advisory_id}/dismiss")
def dismiss_energy_advisory(advisory_id: str) -> dict:
    """第一级异常：人类忽略 Agent 的方案，不执行任何动作。"""

    try:
        return agent.dismiss_advisory(advisory_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
