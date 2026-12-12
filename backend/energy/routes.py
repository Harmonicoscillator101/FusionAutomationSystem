"""电站网络的纯 payload 构建函数与 HTTP 路由。"""

from fastapi import APIRouter, Query

from ..digital_twin import DEVICES, sample_telemetry, utc_timestamp
from .sites import STATIONS, network_snapshot, select_stations, station_label


router = APIRouter(prefix="/api/network", tags=["energy"])


def current_device_gross_mw() -> dict[str, float]:
    """读取当前各装置的毛电功率，供网络快照使用。"""

    return {
        frame["device"]["id"]: frame["outputs"]["gross_electric_mwe"]
        for frame in sample_telemetry(None)["devices"]
    }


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


@router.get("")
def network(stations: int = Query(5, ge=5, le=10)) -> dict:
    """返回指定数量电站的当前网络快照。"""

    return build_network_payload(stations, current_device_gross_mw())


@router.get("/stations")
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
