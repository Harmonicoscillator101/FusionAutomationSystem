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


# ---------------------------------------------------------------------------
# 装置回环功率（厂用电）：装置接口的“能量输入”一侧
# ---------------------------------------------------------------------------
# 装置对能源侧暴露两个方向的能量：``outputs.gross_electric_mwe`` 是毛电输出，
# 装置自身运行还要从站内取电（加热与电流驱动电源、磁体电源、低温与真空系统），
# 这部分叫回环功率（recirculating power），是“能量输入”接口。
#
# 这里按**运行阶段**给出回环比例，再折回并网功率：
#   net = gross × (1 − r(phase)) × h
# 其中 h 由站点 ``net_fraction`` 反解，使“设计工况（平顶）”下净出力与旧口径
# 完全一致，因此历史数字与测试不受影响，只有阶段变化才产生偏差。
#
# 注意：``net_fraction`` 是团队既定的分站并网系数，不能改动；回环比例必须
# 小于 1 − net_fraction，否则会与既有权重冲突。

RECIRC_AT_FLAT_TOP: dict[str, float] = {
    "tokamak-01": 0.060,
    "tokamak-02": 0.060,
    "stellarator-01": 0.050,
    "frc-01": 0.070,
}
RECIRC_DEFAULT = 0.050

# 阶段倍率：爬升时加热与磁体电源负荷最高，待机/冷却只保留低温与真空。
PHASE_RECIRC_FACTOR: dict[str, float] = {
    "flat_top": 1.0,
    "ramp_up": 1.7,
    "ramp_down": 1.4,
    "cooldown": 0.5,
    "complete": 0.0,
    "idle": 0.35,
}
PHASE_DEFAULT_FACTOR = 1.0


def device_recirc_fraction(device_id: str, phase: str | None = None) -> float:
    """返回某装置在当前阶段的回环功率比例（0–0.5）。"""

    base = RECIRC_AT_FLAT_TOP.get(device_id, RECIRC_DEFAULT)
    factor = PHASE_DEFAULT_FACTOR if phase is None else PHASE_RECIRC_FACTOR.get(phase, PHASE_DEFAULT_FACTOR)
    return max(0.0, min(0.5, base * factor))


def station_grid_factor(station: Station) -> float:
    """把站点并网系数还原为“去掉回环功率后的输配折算”。"""

    reference = max((RECIRC_AT_FLAT_TOP.get(device_id, RECIRC_DEFAULT) for device_id in station.devices), default=0.0)
    return station.net_fraction / (1.0 - reference)


def device_net_mw(device_id: str, gross_mw: float, phase: str | None, grid_factor: float) -> float:
    """单台装置的并网功率：毛电扣掉当前阶段的回环功率，再乘输配折算。"""

    gross = _non_negative(gross_mw)
    if gross <= 0.0:
        return 0.0
    return gross * (1.0 - device_recirc_fraction(device_id, phase)) * grid_factor


def station_aux_mw(station: Station, device_gross_mw: dict[str, float], phases: dict[str, str] | None = None) -> float:
    """单站当前被装置自身吃掉、不送上电网的功率（MW）。"""

    phases = phases or {}
    total = 0.0
    for device_id in station.devices:
        gross = _non_negative(device_gross_mw.get(device_id, 0.0))
        total += gross * device_recirc_fraction(device_id, phases.get(device_id))
    return round(total, 4)


def select_stations(count: int) -> tuple[Station, ...]:
    """按配置顺序选择指定数量且不重复的电站。"""

    if not 5 <= count <= 10:
        raise ValueError("station count must be in the range 5..10")
    return STATIONS[:count]


def _non_negative(value: float) -> float:
    return max(0.0, value)


def station_net_mw(
    station: Station,
    device_gross_mw: dict[str, float],
    phases: dict[str, str] | None = None,
) -> float:
    """计算单站上网功率。

    毛电先按装置**当前阶段**的回环功率扣掉厂用电，再乘输配折算。``phases``
    缺省时按设计工况（平顶）计算，等同于旧的 ``毛电 × net_fraction``，因此
    引用旧口径的调用方与历史数字不受影响。
    """

    grid_factor = station_grid_factor(station)
    total = 0.0
    for device_id in station.devices:
        total += device_net_mw(device_id, device_gross_mw.get(device_id, 0.0), (phases or {}).get(device_id), grid_factor)
    return round(total, 3)


def network_snapshot(
    device_gross_mw: dict[str, float],
    stations: tuple[Station, ...] = STATIONS,
    phases: dict[str, str] | None = None,
) -> dict:
    """生成供展示层消费的稳定顺序电站网络快照。"""

    station_rows: list[dict] = []
    total_gross_mw = 0.0
    total_net_mw = 0.0

    for station in stations:
        device_rows: list[dict] = []
        grid_factor = station_grid_factor(station)
        for device_id in station.devices:
            gross_mw = round(_non_negative(device_gross_mw.get(device_id, 0.0)), 3)
            phase = (phases or {}).get(device_id)
            net_mw = round(device_net_mw(device_id, gross_mw, phase, grid_factor), 3)
            recirc_mw = round(gross_mw * device_recirc_fraction(device_id, phase), 3)
            device_rows.append(
                {
                    "id": device_id,
                    "gross_mw": gross_mw,
                    "net_mw": net_mw,
                    "aux_mw": recirc_mw,
                    "phase": phase,
                    "recirc_fraction": round(device_recirc_fraction(device_id, phase), 4),
                }
            )

        gross_mw = round(sum(row["gross_mw"] for row in device_rows), 3)
        net_mw = station_net_mw(station, device_gross_mw, phases)
        phase = next(((phases or {}).get(device_id) for device_id in station.devices if (phases or {}).get(device_id)), None)
        station_rows.append(
            {
                "id": station.id,
                "name": station.name,
                "city": station.city,
                "net_mw": net_mw,
                "gross_mw": gross_mw,
                "aux_mw": round(sum(row["aux_mw"] for row in device_rows), 3),
                "phase": phase,
                "net_fraction": station.net_fraction,
                "device_count": len(station.devices),
                "devices": device_rows,
            }
        )
        total_gross_mw += gross_mw
        total_net_mw += net_mw

    gross_total = round(total_gross_mw, 3)
    net_total = round(total_net_mw, 3)
    aux_total = round(sum(row["aux_mw"] for row in station_rows), 3)
    loss_total = max(0.0, round(gross_total - net_total, 3))
    return {
        "stations": station_rows,
        "totals": {
            "gross_mw": gross_total,
            "net_mw": net_total,
            "aux_mw": aux_total,
            "loss_mw": loss_total,
            "station_count": len(station_rows),
            "device_count": sum(row["device_count"] for row in station_rows),
        },
    }


def station_label(station: Station) -> str:
    """返回供前端直接显示的人类可读站点标签。"""

    return f"{station.city} · {station.name}"
