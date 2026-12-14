"""电站层纯计算模块。

本模块只包含纯函数、普通数据结构和不可变 dataclass，不导入 FastAPI 或
``backend.digital_twin``，不读取全局运行状态，也不读写文件。所有计算都可
在后续 tick() 的锁内高频调用，并可直接在单元测试中执行而无需启动服务。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Station:
    """聚变电站及其并网参数。

    ``storage_power_mw`` 为储能额定放电功率（MW），``storage_energy_mwh`` 为
    可用容量（MWh）。两者都显式给出，不再由城市负荷临时推算，也不再保留
    “配置里有、计算里没有”的备用容量字段；当前取“负荷的 30% × 30 分钟”的
    演示级铭牌，换真实 2 小时系统只需改这两个数。
    """

    id: str
    name: str
    city: str
    devices: tuple[str, ...]
    net_fraction: float
    city_load_mw: float = 0.0
    storage_power_mw: float = 0.05
    storage_energy_mwh: float = 0.025


STATIONS: tuple[Station, ...] = (
    Station("station-01", "宁波聚变电站", "宁波", ("tokamak-01",), 0.94, 0.55, 0.165, 0.083),
    Station("station-02", "合肥聚变电站", "合肥", ("tokamak-02",), 0.89, 0.03, 0.050, 0.025),
    Station("station-03", "成都聚变电站", "成都", ("stellarator-01",), 0.91, 3.60, 1.080, 0.540),
    Station("station-04", "西安聚变电站", "西安", ("frc-01",), 0.87, 0.07, 0.050, 0.025),
    Station("station-05", "深圳聚变电站", "深圳", (), 0.96, 0.28, 0.084, 0.042),
    Station("station-06", "包头聚变电站", "包头", (), 0.85, 0.09, 0.050, 0.025),
    Station("station-07", "上海聚变电站", "上海", (), 0.92, 0.26, 0.078, 0.039),
    Station("station-08", "武汉聚变电站", "武汉", (), 0.88, 0.16, 0.050, 0.025),
    Station("station-09", "兰州聚变电站", "兰州", (), 0.86, 0.06, 0.050, 0.025),
    Station("station-10", "青岛聚变电站", "青岛", (), 0.93, 0.10, 0.050, 0.025),
)


def station_by_id(station_id: str) -> Station:
    """按稳定的站点 id 查找电站。"""

    for station in STATIONS:
        if station.id == station_id:
            return station
    raise KeyError(f"unknown station id: {station_id}")


def select_stations(count: int) -> tuple[Station, ...]:
    """按配置顺序选择指定数量且不重复的电站。"""

    if not 5 <= count <= 10:
        raise ValueError("station count must be in the range 5..10")
    return STATIONS[:count]


def _non_negative(value: float) -> float:
    return max(0.0, value)


def station_net_mw(station: Station, device_gross_mw: dict[str, float]) -> float:
    """计算单站扣除厂用电和输电损耗后的上网功率。"""

    gross_mw = sum(_non_negative(device_gross_mw.get(device_id, 0.0)) for device_id in station.devices)
    return round(gross_mw * station.net_fraction, 3)


def network_snapshot(
    device_gross_mw: dict[str, float],
    stations: tuple[Station, ...] = STATIONS,
) -> dict:
    """生成供展示层消费的稳定顺序电站网络快照。"""

    station_rows: list[dict] = []
    total_gross_mw = 0.0
    total_net_mw = 0.0

    for station in stations:
        device_rows: list[dict] = []
        for device_id in station.devices:
            gross_mw = round(_non_negative(device_gross_mw.get(device_id, 0.0)), 3)
            net_mw = round(gross_mw * station.net_fraction, 3)
            device_rows.append({"id": device_id, "gross_mw": gross_mw, "net_mw": net_mw})

        gross_mw = round(sum(row["gross_mw"] for row in device_rows), 3)
        net_mw = station_net_mw(station, device_gross_mw)
        station_rows.append(
            {
                "id": station.id,
                "name": station.name,
                "city": station.city,
                "net_mw": net_mw,
                "gross_mw": gross_mw,
                "net_fraction": station.net_fraction,
                "device_count": len(station.devices),
                "devices": device_rows,
            }
        )
        total_gross_mw += gross_mw
        total_net_mw += net_mw

    gross_total = round(total_gross_mw, 3)
    net_total = round(total_net_mw, 3)
    loss_total = max(0.0, round(gross_total - net_total, 3))
    return {
        "stations": station_rows,
        "totals": {
            "gross_mw": gross_total,
            "net_mw": net_total,
            "loss_mw": loss_total,
            "station_count": len(station_rows),
            "device_count": sum(row["device_count"] for row in station_rows),
        },
    }


def station_label(station: Station) -> str:
    """返回供前端直接显示的人类可读站点标签。"""

    return f"{station.city} · {station.name}"
