"""电站网络的纯 payload 构建函数与 HTTP 路由。"""

from time import monotonic
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query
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
from . import grid, plan as plan_builder


router = APIRouter(prefix="/api", tags=["energy"])


class InjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str
    station: str
    device: str | None = None
    duration_seconds: float = Field(default=20.0, ge=5.0, le=120.0)
    magnitude: float | None = None


def current_device_gross_mw() -> dict[str, float]:
    """读取当前各装置的毛电功率，供网络快照使用。

    必须走 ``digital_twin.snapshot`` 的阶段感知口径：托卡马克的脉冲阶段、
    保护锁死与全系统演示故障只存在于这条路径上。此前按 ``inputs`` 重算，
    会出现"Mission 已保护停机、能源侧仍按额定出力发电"的跨页矛盾。
    """

    with state_lock:
        result = {}
        now = monotonic()
        for device_id in DEVICES:
            device = device_metadata(device_id)
            state = current_state(device)
            result[device_id] = snapshot(device, state, now)["outputs"]["gross_electric_mwe"]
        return result


def build_network_payload(count: int, device_gross_mw: dict[str, float], balance: dict | None = None) -> dict:
    """构建稳定、可直接返回给前端的电站网络数据。

    ``balance`` 若给出，站点行的净出力与缺口一律取运行态缓存值。否则
    ``network`` 会按输入工况重算，和同一响应里的 ``balance`` 打架。
    """

    selected_stations = select_stations(count)
    network = network_snapshot(device_gross_mw, selected_stations)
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
        {"id": device_id, "gross_mw": round(device_gross_mw[device_id], 3)}
        for device_id in DEVICES
        if device_id in device_gross_mw
    ]
    return {
        "query": {"stations": count, "available": len(STATIONS)},
        "devices": devices,
        "network": network,
        "totals": network["totals"],
        "updated_at": utc_timestamp(),
    }


@router.get("/network")
def network(stations: int = Query(5, ge=5, le=10)) -> dict:
    """返回指定数量电站的当前网络快照。"""

    balance = balance_snapshot()
    payload = build_network_payload(stations, current_device_gross_mw(), balance)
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
        result_nodes.append({key: node[key] for key in ("id", "name", "city", "level", "soc", "net_mw", "demand_mw", "import_mw", "export_mw", "unmet_mw")} | {"x": x, "y": y})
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
def read_plan(stations: int = Query(10, ge=5, le=10)) -> dict:
    """返回事前 / 事中 / 事后三段式处置方案。"""

    balance = balance_snapshot()
    now = monotonic()
    events = summarize(runtime.active_events(now), now)
    payload = plan_builder.build_plan(balance, events)
    payload["generated_at"] = utc_timestamp()
    payload["stations"] = stations
    return payload
