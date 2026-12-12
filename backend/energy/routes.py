"""电站网络的纯 payload 构建函数与 HTTP 路由。"""

from time import monotonic
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from ..digital_twin import DEVICES, current_state, device_metadata, state_lock, utc_timestamp
from ..plasma import calculate_outputs, equilibrium_volumes
from .sites import STATIONS, network_snapshot, select_stations, station_label
from .runtime import snapshot as balance_snapshot
from . import runtime
from .events import DEFAULT_MAGNITUDE, InjectedEvent, summarize, validate


router = APIRouter(prefix="/api", tags=["energy"])


class InjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str
    station: str
    device: str | None = None
    duration_seconds: float = Field(default=20.0, ge=5.0, le=120.0)
    magnitude: float | None = None


def current_device_gross_mw() -> dict[str, float]:
    """读取当前各装置的毛电功率，供网络快照使用。"""

    with state_lock:
        result = {}
        for device_id in DEVICES:
            device = device_metadata(device_id)
            state = current_state(device)
            result[device_id] = calculate_outputs(
                state.inputs, equilibrium_volumes(device["model"])
            )["gross_electric_mwe"]
        return result


def build_network_payload(count: int, device_gross_mw: dict[str, float]) -> dict:
    """构建稳定、可直接返回给前端的电站网络数据。"""

    selected_stations = select_stations(count)
    network = network_snapshot(device_gross_mw, selected_stations)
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

    payload = build_network_payload(stations, current_device_gross_mw())
    payload["balance"] = balance_snapshot()
    return payload


@router.get("/network/stations")
def station_configs() -> list[dict]:
    """返回全部电站的静态配置。"""

    return [
        {
            "id": station.id,
            "name": station.name,
            "city": station.city,
            "label": station_label(station),
            "net_fraction": station.net_fraction,
            "reserve_mw": station.reserve_mw,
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
    runtime.inject(event)
    return {
        "id": event.id,
        "kind": event.kind,
        "station": event.station_id,
        "device": event.device_id,
        "duration_seconds": event.duration_seconds,
        "magnitude": event.magnitude,
        "expires_at_seconds": started + event.duration_seconds,
    }


@router.get("/inject")
def injected_events() -> dict:
    now = monotonic()
    return {"events": summarize(runtime.active_events(now), now)}
