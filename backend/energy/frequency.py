"""系统频率与惯量：单区域摆动方程 + 一次调频 + 储能快速频率响应 + 二次调频。

本模块是纯计算，不持有全局状态。调用方每个 tick 传入一次功率缺额和上次的
频率状态，拿回新的频率状态。这样频率可以单独在单元测试里用任意步长推进，
不必启动服务，也不会污染 runtime 的锁内状态。

物理口径（答辩可直接引用）：

* 单区域转子运动方程 ``2H dΔf/dt = f0 (ΔP_pu - ΔP_gov - ΔP_ffr - ΔP_agc - D Δf)``，
  其中 ``ΔP_pu`` 以系统基准容量 ``SYSTEM_BASE_MVA`` 为单位。
* 惯量只来自**本区域在线同步机组**与上级电网等值惯量；上级电网联络线按
  异步互联处理，不提供转动惯量。这正是聚变堆并网最需要说清的一点：单机
  容量大，跳机瞬间的功率缺额只能靠本区域惯量与储能顶住。
* 一次调频为 5% 调差、带死区的一阶惯性环节；储能快速频率响应取更硬的
  2% 调差、时间常数 0.1 s；二次调频为频率偏差的积分，约 20 s 量级。
* 频率越限单独判定，不并进站级缺口等级，避免把两套口径混成一个数。
"""

from __future__ import annotations

from dataclasses import dataclass, replace

F0 = 50.0                       # 额定频率 Hz
SYSTEM_BASE_MVA = 60.0          # 演示用系统基准容量，含上级电网等值
GRID_EQUIVALENT_MVA = 20.0      # 上级电网等值惯量容量
GRID_EQUIVALENT_H = 3.0         # 上级电网等值惯量常数 s

GOVERNOR_DROOP = 0.05           # 一次调频调差 5%
GOVERNOR_DEADBAND_HZ = 0.03     # 一次调频死区
GOVERNOR_TAU_S = 1.5            # 一次调频响应时间常数
GOVERNOR_RESERVE_FRACTION = 0.05  # 在线机组可提供的一次调频备用比例

FFR_DROOP = 0.02                # 储能快速频率响应调差
FFR_DEADBAND_HZ = 0.02
FFR_TAU_S = 0.1

AGC_GAIN = 0.004                # 二次调频积分增益，1/s
AGC_LIMIT = 0.01                # 二次调频出力上限（标幺，约 0.6 MW）
DAMPING = 0.015                 # 负荷阻尼系数 D，标幺/Hz
POOL_GOVERNOR_FRACTION = 0.02   # 上级电网等值机组可提供的一次调频备用比例

FREQ_LEVEL1_HZ = 49.80
FREQ_LEVEL2_HZ = 49.50
ROCOF_LEVEL1_HZ_S = 0.80
ROCOF_LEVEL2_HZ_S = 1.50
FREQ_TRIP_HZ = 47.00            # 低频减载动作线，仅用于文案

SUBSTEP_SECONDS = 0.05          # 摆动方程内部积分步长，比 0.5 s 的 tick 细

# 装置铭牌：额定容量（MVA）与惯量常数（s）。托卡马克/仿星器取典型汽轮机组量级。
DEVICE_RATED_MVA: dict[str, float] = {
    "tokamak-01": 1.0,
    "tokamak-02": 0.1,
    "stellarator-01": 6.0,
    "frc-01": 0.2,
}
DEVICE_INERTIA_H: dict[str, float] = {
    "tokamak-01": 5.0,
    "tokamak-02": 4.0,
    "stellarator-01": 4.5,
    "frc-01": 2.0,
}


@dataclass(frozen=True)
class FrequencyState:
    """频率环的可变状态；用不可变 dataclass 便于快照与回放。"""

    hz: float = F0
    rocof_hz_s: float = 0.0
    governor_pu: float = 0.0
    ffr_pu: float = 0.0
    agc_pu: float = 0.0
    nadir_hz: float = F0
    peak_hz: float = F0
    collapsed: bool = False


def system_inertia(gross_mw: dict[str, float]) -> tuple[float, float]:
    """按在线机组算等效惯量常数与基准容量。

    返回 ``(h_sys, base_mva)``。没有在线机组时退化为只有上级电网等值惯量，
    频率环仍可运行，只是更容易被扰动。
    """

    weighted = GRID_EQUIVALENT_H * GRID_EQUIVALENT_MVA
    capacity = GRID_EQUIVALENT_MVA
    for device_id, gross in gross_mw.items():
        if gross <= 0.0:
            continue
        rated = DEVICE_RATED_MVA.get(device_id, 0.1)
        weighted += DEVICE_INERTIA_H.get(device_id, 3.0) * rated
        capacity += rated
    h_sys = weighted / capacity if capacity > 0 else GRID_EQUIVALENT_H
    return round(h_sys, 3), SYSTEM_BASE_MVA


def _clip(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def frequency_targets(
    deviation_hz: float,
    governor_capacity_pu: float,
    ffr_capacity_pu: float,
) -> tuple[float, float]:
    """按调差与死区算一次调频和储能快速频率响应的目标出力。"""

    if abs(deviation_hz) <= GOVERNOR_DEADBAND_HZ:
        governor = 0.0
    else:
        governor = _clip(-deviation_hz / (GOVERNOR_DROOP * F0), 0.0, governor_capacity_pu)
    if abs(deviation_hz) <= FFR_DEADBAND_HZ:
        ffr = 0.0
    else:
        ffr = _clip(-deviation_hz / (FFR_DROOP * F0), 0.0, ffr_capacity_pu)
    return governor, ffr


def step(
    state: FrequencyState,
    imbalance_mw: float,
    online_gross_mw: dict[str, float],
    storage_headroom_mw: float,
    dt_seconds: float,
) -> FrequencyState:
    """推进一次频率动态。

    ``imbalance_mw`` 为“同步机组出力 − 负荷”，超出部分由上级电网在下一个
    调度拍接管；本函数只管这之前 0.5 s 内的频率跌落与恢复。
    """

    if dt_seconds <= 0:
        return state
    h_sys, base_mva = system_inertia(online_gross_mw)
    # 一次调频备用只能来自**真正在线发电的机组**：机组跳掉就没有备用，
    # 否则会出现"全厂停机、调频却凭空出力"的假支撑。上级电网只按等值
    # 机组给 2% 的刚性支援。
    online_mw = sum(value for value in online_gross_mw.values() if value > 0)
    governor_capacity_pu = (
        GOVERNOR_RESERVE_FRACTION * online_mw + POOL_GOVERNOR_FRACTION * GRID_EQUIVALENT_MVA
    ) / base_mva
    ffr_capacity_pu = max(0.0, storage_headroom_mw) / base_mva

    hz = state.hz
    governor = state.governor_pu
    ffr = state.ffr_pu
    agc = state.agc_pu
    rocof = 0.0
    steps = max(1, int(round(dt_seconds / SUBSTEP_SECONDS)))
    sub = dt_seconds / steps

    for _ in range(steps):
        deviation = hz - F0
        gov_target, ffr_target = frequency_targets(deviation, governor_capacity_pu, ffr_capacity_pu)
        governor += (gov_target - governor) * min(1.0, sub / GOVERNOR_TAU_S)
        ffr += (ffr_target - ffr) * min(1.0, sub / FFR_TAU_S)
        agc = _clip(agc - deviation * AGC_GAIN * sub, -AGC_LIMIT, AGC_LIMIT)
        surplus_pu = imbalance_mw / base_mva + governor + ffr + agc
        rocof = F0 * (surplus_pu - DAMPING * deviation) / (2.0 * h_sys)
        hz += rocof * sub
        if hz < FREQ_TRIP_HZ - 1.0:
            hz = FREQ_TRIP_HZ - 1.0

    collapsed = hz <= FREQ_TRIP_HZ
    return replace(
        state,
        hz=round(hz, 4),
        rocof_hz_s=round(rocof, 4),
        governor_pu=round(governor, 5),
        ffr_pu=round(ffr, 5),
        agc_pu=round(agc, 5),
        nadir_hz=round(min(state.nadir_hz, hz), 4),
        peak_hz=round(max(state.peak_hz, hz), 4),
        collapsed=collapsed,
    )


def classify(state: FrequencyState) -> dict:
    """按频率绝对值与频率变化率判定频率告警等级。"""

    reasons: list[str] = []
    level = 0
    if state.collapsed:
        reasons.append(f"频率 {state.hz:.3f} Hz 已低于低频减载线 {FREQ_TRIP_HZ:.1f} Hz")
        level = 2
    if state.hz <= FREQ_LEVEL2_HZ:
        reasons.append(f"频率 {state.hz:.3f} Hz <= {FREQ_LEVEL2_HZ:.2f} Hz")
        level = 2
    elif state.hz <= FREQ_LEVEL1_HZ:
        reasons.append(f"频率 {state.hz:.3f} Hz <= {FREQ_LEVEL1_HZ:.2f} Hz")
        level = max(level, 1)
    if abs(state.rocof_hz_s) >= ROCOF_LEVEL2_HZ_S:
        reasons.append(f"RoCoF {state.rocof_hz_s:+.3f} Hz/s 超过 ±{ROCOF_LEVEL2_HZ_S:.2f}")
        level = 2
    elif abs(state.rocof_hz_s) >= ROCOF_LEVEL1_HZ_S:
        reasons.append(f"RoCoF {state.rocof_hz_s:+.3f} Hz/s 超过 ±{ROCOF_LEVEL1_HZ_S:.2f}")
        level = max(level, 1)
    return {"level": level, "reasons": reasons}


def snapshot(state: FrequencyState, imbalance_mw: float, online_gross_mw: dict[str, float], storage_headroom_mw: float) -> dict:
    """把频率状态整理成前端可直接消费的字段。"""

    h_sys, base_mva = system_inertia(online_gross_mw)
    verdict = classify(state)
    return {
        "hz": round(state.hz, 3),
        "nominal_hz": F0,
        "rocof_hz_s": round(state.rocof_hz_s, 3),
        "inertia_h": h_sys,
        "base_mva": base_mva,
        "nadir_hz": round(state.nadir_hz, 3),
        "peak_hz": round(state.peak_hz, 3),
        "imbalance_mw": round(imbalance_mw, 3),
        "governor_mw": round(state.governor_pu * base_mva, 3),
        "ffr_mw": round(state.ffr_pu * base_mva, 3),
        "agc_mw": round(state.agc_pu * base_mva, 3),
        "storage_headroom_mw": round(max(0.0, storage_headroom_mw), 3),
        "level": verdict["level"],
        "reasons": verdict["reasons"],
        "collapsed": state.collapsed,
        "level1_hz": FREQ_LEVEL1_HZ,
        "level2_hz": FREQ_LEVEL2_HZ,
    }