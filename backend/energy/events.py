"""描述扰动对电站的影响倍率。

本模块是纯函数，不持有状态；事件状态的保存与过期由 runtime.py 负责。
"""

from __future__ import annotations

from dataclasses import dataclass

from .sites import station_by_id

EVENT_KINDS = ("device_trip", "storage_fault", "line_limit", "load_surge", "fuel_interrupt")
EVENT_LABELS = {
    "device_trip": "装置跳机",
    "storage_fault": "储能故障",
    "line_limit": "线路受限",
    "load_surge": "城市负荷突增",
    "fuel_interrupt": "燃料供应中断",
}
DEFAULT_MAGNITUDE = {"device_trip": 0.8, "storage_fault": 0.8, "line_limit": 0.5, "load_surge": 0.4, "fuel_interrupt": 0.8}


@dataclass(frozen=True)
class InjectedEvent:
    id: str
    kind: str
    station_id: str
    device_id: str | None
    started: float
    duration_seconds: float
    magnitude: float

    def expired(self, now: float) -> bool:
        return now - self.started >= self.duration_seconds

    def remaining(self, now: float) -> float:
        return max(0.0, self.duration_seconds - (now - self.started))


def validate(station_id: str, device_id: str | None, kind: str, magnitude: float) -> None:
    if kind not in EVENT_KINDS:
        raise ValueError(f"unknown event kind: {kind}")
    try:
        station = station_by_id(station_id)
    except KeyError as exc:
        raise ValueError(f"unknown station id: {station_id}") from exc
    if not 0.05 <= magnitude <= 0.95:
        raise ValueError("magnitude must be between 0.05 and 0.95")
    if kind == "device_trip":
        if not device_id:
            raise ValueError("device_trip requires a device_id")
        if device_id not in station.devices:
            raise ValueError(f"device {device_id} does not belong to station {station_id}")


def generation_factor(events: list[InjectedEvent], now: float, station_id: str) -> tuple[float, set[str]]:
    factor = 1.0
    cut: set[str] = set()
    for event in events:
        if event.station_id != station_id or event.expired(now):
            continue
        if event.kind == "device_trip" and event.device_id is not None:
            cut.add(event.device_id)
        elif event.kind == "fuel_interrupt":
            factor *= 0.2
    return round(factor, 3), cut


def load_factor(events: list[InjectedEvent], now: float, station_id: str) -> float:
    """负荷倍率取同类事件中的最大值，不做累乘。

    旧实现对每个事件累乘 ``1 + magnitude``：两次 0.5 会得到 2.25 倍而不是
    2.0 倍，连点五次可到 28 倍，界面上无法解释。改为取最强的一次，配合
    :func:`runtime.upsert` 的同站同类替换，注入行为可预期。
    """

    strongest = 0.0
    for event in events:
        if event.station_id == station_id and event.kind == "load_surge" and not event.expired(now):
            strongest = max(strongest, event.magnitude)
    return round(1.0 + strongest, 3)


def net_factor(events: list[InjectedEvent], now: float, station_id: str) -> float:
    """出力受限倍率同样取最强的一次，不累乘。"""

    strongest = 0.0
    for event in events:
        if event.station_id == station_id and event.kind == "line_limit" and not event.expired(now):
            strongest = max(strongest, event.magnitude)
    return round(1.0 - strongest, 3)


def storage_available(events: list[InjectedEvent], now: float, station_id: str) -> bool:
    return not any(
        event.station_id == station_id and event.kind == "storage_fault" and not event.expired(now)
        for event in events
    )


def summarize(events: list[InjectedEvent], now: float) -> list[dict]:
    active = sorted((event for event in events if not event.expired(now)), key=lambda event: event.started)
    return [{
        "id": event.id,
        "kind": event.kind,
        "station_id": event.station_id,
        "device_id": event.device_id,
        "remaining_seconds": round(event.remaining(now), 3),
        "magnitude": round(event.magnitude, 3),
    } for event in active]
