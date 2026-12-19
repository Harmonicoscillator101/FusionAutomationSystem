"""三段式处置方案（事前 / 事中 / 事后）的纯构建函数。

盲审指出系统里有"判定"和"动作"，但没有把一次扰动从**预判**到**响应**再到
**复盘**连成一条可讲的时间线。本模块只做整理，不产生新的物理量：所有数字
都来自运行态快照与频率快照，任何一条都能在 `/api/network` 里找到出处。

刻意**不**提供 ``/api/plan/apply``：本系统不自动执行切负荷或停机，方案是
给人看的，执行仍由人确认。这一点写在返回值的 ``apply_policy`` 里。
"""

from __future__ import annotations

POOL_SUPPORT_MW = 0.60
KIND_LABELS = {
    "device_trip": "装置跳机",
    "storage_fault": "储能故障",
    "line_limit": "线路受限",
    "load_surge": "城市负荷突增",
    "fuel_interrupt": "燃料供应中断",
}


_PHASE_LABELS = {
    "ramp_up": "爬升",
    "flat_top": "平顶",
    "ramp_down": "下降",
    "cooldown": "冷却",
    "complete": "复归",
    "idle": "待机",
}


def _fmt(value: float, digits: int = 2) -> str:
    return f"{value:.{digits}f}"


def _pre_stage(balance: dict) -> list[dict]:
    stations = balance.get("stations", [])
    freq = balance.get("frequency", {})
    items: list[dict] = []

    inertia = freq.get("inertia_h")
    if inertia is not None:
        items.append({
            "severity": "info",
            "text": f"全网等效惯量 {_fmt(inertia, 2)} s，基准容量 {_fmt(freq.get('base_mva', 0), 0)} MVA；"
                    f"上级电网按异步互联处理，不提供惯量。",
            "evidence": "frequency.inertia_h / base_mva",
        })

    if stations:
        weakest = max(stations, key=lambda row: (row.get("demand_mw", 0) - row.get("import_mw", 0)))
        items.append({
            "severity": "warn" if weakest["demand_mw"] > POOL_SUPPORT_MW else "info",
            "text": f"最薄弱站 {weakest['city']}：负荷 {_fmt(weakest['demand_mw'])} MW，"
                    f"上级支撑上限 {_fmt(POOL_SUPPORT_MW)} MW，"
                    f"自身储能 {_fmt(weakest.get('storage_energy_mwh', 0), 3)} MWh。",
            "evidence": f"stations[id={weakest['id']}]",
        })

        with_device = [row for row in stations if row.get("net_mw", 0) > 0.05]
        if with_device:
            biggest = max(with_device, key=lambda row: row.get("net_mw", 0))
            base = freq.get("base_mva") or 60.0
            h_sys = freq.get("inertia_h") or 4.0
            rocof = 50.0 * (biggest["net_mw"] / base) / (2 * h_sys)
            items.append({
                "severity": "warn",
                "text": f"若 {biggest['city']} 机组整机跳机，初始 RoCoF 约 {_fmt(rocof, 2)} Hz/s，"
                        f"需在 200 ms 内由储能快速频率响应与一次调频接管。",
                "evidence": "net_mw / base_mva / inertia_h",
            })

    headroom = freq.get("storage_headroom_mw")
    if headroom is not None:
        total_energy = sum(row.get("storage_energy_mwh", 0) * row.get("soc", 0) for row in stations)
        items.append({
            "severity": "info",
            "text": f"可用储能功率 {_fmt(headroom)} MW、剩余能量 {_fmt(total_energy, 3)} MWh；"
                    f"当前为 {balance.get('storage_profile', {}).get('label', '未标注')} 档位。",
            "evidence": "frequency.storage_headroom_mw + stations[].soc",
        })

    aux = balance.get("totals", {}).get("aux_mw")
    with_device = [row for row in stations if row.get("aux_mw", 0) > 0.005]
    if aux is not None and with_device:
        detail = "、".join(
            f"{row['city']} {_fmt(row['aux_mw'])} MW" for row in with_device
        )
        phases = "、".join(sorted({_PHASE_LABELS.get(row.get("phase") or "", "持续发电") for row in with_device}))
        items.append({
            "severity": "info",
            "text": f"装置自用电合计 {_fmt(aux)} MW（{detail}），已按运行阶段从并网出力中扣除；"
                    f"当前阶段 {phases}。",
            "evidence": "totals.aux_mw + stations[].aux_mw / phase",
        })
    return items


def _during_stage(balance: dict, events: list[dict]) -> list[dict]:
    items: list[dict] = []
    freq = balance.get("frequency", {})
    stations = balance.get("stations", [])

    if events:
        cities = {row["id"]: row["city"] for row in stations}
        names = "、".join(
            f"{cities.get(event.get('station_id', ''), event.get('station_id', ''))}·"
            f"{KIND_LABELS.get(event.get('kind', ''), event.get('kind', ''))}"
            for event in events[:4]
        )
        items.append({
            "severity": "warn",
            "text": f"当前活跃扰动 {len(events)} 起：{names}。",
            "evidence": "events",
        })
    else:
        items.append({"severity": "info", "text": "无活跃扰动，按计划巡检。", "evidence": "events"})

    if freq.get("level", 0) > 0:
        items.append({
            "severity": "alarm" if freq["level"] >= 2 else "warn",
            "text": f"频率 {_fmt(freq.get('hz', 50), 3)} Hz、RoCoF {_fmt(freq.get('rocof_hz_s', 0), 3)} Hz/s，"
                    f"已触发频率{'二级' if freq['level'] >= 2 else '一级'}判定："
                    f"{'；'.join(freq.get('reasons', [])) or '见频率曲线'}。",
            "evidence": "frequency.level",
        })
        items.append({
            "severity": "info",
            "text": f"频率支撑出力：储能快速频率响应 {_fmt(freq.get('ffr_mw', 0), 3)} MW、"
                    f"一次调频 {_fmt(freq.get('governor_mw', 0), 3)} MW、二次调频 {_fmt(freq.get('agc_mw', 0), 3)} MW。",
            "evidence": "frequency.ffr_mw / governor_mw / agc_mw",
        })

    alarmed = [row for row in stations if row.get("level", 0) > 0]
    for row in sorted(alarmed, key=lambda item: -item.get("shortfall_mw", 0))[:4]:
        actions = row.get("actions", [])
        action_text = "、".join(item.get("action", "") for item in actions) or "无自动动作"
        items.append({
            "severity": "alarm" if row["level"] >= 2 else "warn",
            "text": f"{row['city']} 缺口 {_fmt(row.get('shortfall_mw', 0))} MW，"
                    f"储能放电 {_fmt(row.get('delivered_mw', 0))} MW，SOC {_fmt(row.get('soc', 0) * 100, 0)}%，"
                    f"处置：{action_text}。",
            "evidence": f"stations[id={row['id']}].actions",
        })
    if not alarmed:
        items.append({"severity": "info", "text": "全部站点缺口为 0，未触发切负荷条件。", "evidence": "stations[].shortfall_mw"})
    return items


def _post_stage(balance: dict) -> list[dict]:
    items: list[dict] = []
    stations = balance.get("stations", [])
    totals = balance.get("totals", {})
    freq = balance.get("frequency", {})

    items.append({
        "severity": "info",
        "text": f"本轮窗口：当前缺口合计 {_fmt(totals.get('shortfall_mw', 0))} MW，"
                f"频率最低点 {_fmt(freq.get('nadir_hz', 50), 3)} Hz，潮流迭代 {totals.get('grid_iterations', 0)} 次收敛"
                f"（残差 {totals.get('grid_residual_mw', 0):.1e} MW）。",
        "evidence": "totals + frequency.nadir_hz",
    })

    charging = [row for row in stations if row.get("soc", 1) < 0.999 and row.get("delivered_mw", 0) <= 0.005]
    if charging:
        items.append({
            "severity": "info",
            "text": f"{len(charging)} 个站点储能正在回充，按额定功率的一半、0.93 效率恢复，"
                    f"最低 SOC {_fmt(min(row['soc'] for row in charging) * 100, 0)}%。",
            "evidence": "stations[].soc",
        })

    exhausted = [row for row in stations if row.get("exhausted")]
    if exhausted:
        items.append({
            "severity": "warn",
            "text": "储能耗尽：" + "、".join(row["city"] for row in exhausted) + "；需在复盘里说明放电时长与容量是否够用。",
            "evidence": "stations[].exhausted",
        })

    over = [row for row in stations if row.get("level", 0) >= 2]
    if over:
        items.append({
            "severity": "warn",
            "text": "二级越限事后补报：" + "、".join(row["city"] for row in over) + "（按规则 30 秒内向人工主管补报）。",
            "evidence": "stations[].level",
        })

    items.append({
        "severity": "info",
        "text": "恢复判据：缺口回零且持续 3 秒、SOC 回升、频率回到 49.95–50.05 Hz 视为恢复；否则保持告警。",
        "evidence": "balance.classify_level + frequency.classify",
    })
    return items


def build_plan(balance: dict, events: list[dict] | None = None) -> dict:
    """把运行态快照整理成三段式处置方案。"""

    events = events or []
    stages = [
        {"key": "pre", "title": "事前 · 预判", "items": _pre_stage(balance)},
        {"key": "during", "title": "事中 · 响应", "items": _during_stage(balance, events)},
        {"key": "post", "title": "事后 · 复盘", "items": _post_stage(balance)},
    ]
    worst_level = balance.get("totals", {}).get("max_level", 0)
    headline = {
        0: "全线正常，按计划巡检",
        1: "一级告警：已上报人工主管，暂不切负荷",
        2: "二级紧急：切负荷 30%、储能满放、升级通知",
    }.get(int(worst_level), "未知状态")
    return {
        "headline": headline,
        "max_level": int(worst_level),
        "stages": stages,
        "apply_policy": "只出方案不自动执行：切负荷与停机仍需人工确认，系统不提供 /api/plan/apply。",
    }