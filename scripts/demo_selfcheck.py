r"""FAS 能源侧量化自检脚本。

用途：答辩现场一条命令跑完"注入 → 告警 → 储能顶 → 频率跌落 → 恢复"，
并把可引用的量化数字打印成表；同时校验几条不该被破坏的不变量。

用法（服务需已在 8133 运行）：

    .\.venv\Scripts\python.exe scripts\demo_selfcheck.py
    .\.venv\Scripts\python.exe scripts\demo_selfcheck.py --duration 20 --json out.json

退出码：0 全部通过；1 有不变量被破坏（会列出具体条目）。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8133"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def get(path: str) -> dict:
    with OPENER.open(BASE + path, timeout=10) as response:
        return json.loads(response.read().decode())


def post(path: str, payload: dict) -> tuple[int, dict]:
    request = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode(),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with OPENER.open(request, timeout=10) as response:
            return response.status, json.loads(response.read().decode())
    except urllib.error.HTTPError as error:  # type: ignore[attr-defined]
        return error.code, json.loads(error.read().decode() or "{}")


def sample() -> dict:
    payload = get("/api/network?stations=10")
    balance = payload["balance"]
    freq = balance.get("frequency", {})
    rows = {row["id"]: row for row in balance["stations"]}
    net_network = {row["id"]: row["net_mw"] for row in payload["network"]["stations"]}
    net_balance = {row["id"]: row["net_mw"] for row in balance["stations"]}
    mismatched = [
        key for key in net_network
        if key in net_balance and abs(net_network[key] - net_balance[key]) > 1e-6
    ]
    return {
        "level": max(balance["totals"].get("max_level", 0), freq.get("level", 0)),
        "shortfall": balance["totals"].get("shortfall_mw", 0.0),
        "hz": freq.get("hz", 50.0),
        "rocof": freq.get("rocof_hz_s", 0.0),
        "delivered": sum(row.get("delivered_mw", 0.0) for row in balance["stations"]),
        "soc03": rows.get("station-03", {}).get("soc", 1.0),
        "iterations": balance["totals"].get("grid_iterations", 0),
        "residual": balance["totals"].get("grid_residual_mw", 0.0),
        "mismatched": mismatched,
        "exhausted": any(row.get("exhausted") for row in balance["stations"]),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--duration", type=float, default=20.0, help="注入时长（秒）")
    parser.add_argument("--json", type=Path, default=None, help="把结果另存为 JSON")
    args = parser.parse_args()

    failures: list[str] = []
    baseline = sample()
    print(f"基线：等级 {baseline['level']} · 缺口 {baseline['shortfall']:.2f} MW · "
          f"频率 {baseline['hz']:.3f} Hz · 潮流迭代 {baseline['iterations']} 次")

    started = time.monotonic()
    status, body = post("/api/inject", {
        "kind": "device_trip",
        "station": "station-03",
        "device": "stellarator-01",
        "duration_seconds": args.duration,
    })
    if status != 200:
        print(f"注入失败：{status} {body}")
        return 1

    alarm_delay = None
    peak_shortfall = 0.0
    peak_delivered = 0.0
    nadir = 50.0
    soc_values: list[float] = []
    while time.monotonic() - started < args.duration:
        current = sample()
        elapsed = time.monotonic() - started
        if alarm_delay is None and current["level"] > 0:
            alarm_delay = elapsed
        peak_shortfall = max(peak_shortfall, current["shortfall"])
        peak_delivered = max(peak_delivered, current["delivered"])
        nadir = min(nadir, current["hz"])
        soc_values.append(current["soc03"])
        if current["mismatched"]:
            failures.append("同一响应内 network 与 balance 的站点净出力不一致：" + "、".join(current["mismatched"]))
        time.sleep(0.2)

    recovery = None
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        current = sample()
        if current["level"] == 0:
            recovery = time.monotonic() - started
            break
        time.sleep(0.2)

    plan = get("/api/plan")
    stages = {stage["key"]: len(stage["items"]) for stage in plan.get("stages", [])}

    drops = [round(soc_values[index] - soc_values[index + 1], 5) for index in range(len(soc_values) - 1)]
    drops = [value for value in drops if value > 0]
    steepest = max(drops) if drops else 0.0

    print("")
    print("指标" .ljust(18), "数值")
    print("-" * 46)
    print("告警时延".ljust(18), f"{alarm_delay:.2f} s" if alarm_delay else "未触发（>%.0f s）" % args.duration)
    print("缺口峰值".ljust(18), f"{peak_shortfall:.2f} MW")
    print("储能放电峰值".ljust(18), f"{peak_delivered:.2f} MW")
    print("频率最低点".ljust(18), f"{nadir:.3f} Hz")
    print("单拍 SOC 最大跌幅".ljust(18), f"{steepest * 100:.3f} %/tick")
    print("恢复用时".ljust(18), f"{recovery:.1f} s" if recovery else "未恢复")
    print("潮流迭代/残差".ljust(18), f"{baseline['iterations']} 次 / {baseline['residual']:.2e} MW")
    print("三段式条目".ljust(18), f"事前 {stages.get('pre', 0)} · 事中 {stages.get('during', 0)} · 事后 {stages.get('post', 0)}")

    if alarm_delay is None:
        failures.append("注入后未触发任何告警等级")
    if peak_delivered <= 0.0:
        failures.append("缺口出现但储能未放电")
    if steepest > 0.02:
        failures.append(f"单拍 SOC 跌幅 {steepest * 100:.2f}% 超过 2%，疑似单位错误")
    if nadir > 49.9:
        failures.append(f"频率最低点 {nadir:.3f} Hz 未明显跌落，频率环可能未接入")
    if baseline["residual"] > 0.001:
        failures.append(f"潮流残差 {baseline['residual']:.4f} MW 未收敛")
    if sum(stages.values()) == 0:
        failures.append("/api/plan 未返回条目")

    result = {
        "alarm_delay_s": alarm_delay,
        "peak_shortfall_mw": peak_shortfall,
        "peak_delivered_mw": peak_delivered,
        "nadir_hz": nadir,
        "steepest_soc_drop_per_tick": steepest,
        "recovery_s": recovery,
        "grid_iterations": baseline["iterations"],
        "grid_residual_mw": baseline["residual"],
        "plan_items": stages,
        "failures": failures,
    }
    if args.json:
        args.json.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    print("")
    if failures:
        print("不变量检查：失败")
        for item in failures:
            print("  -", item)
        return 1
    print("不变量检查：通过（响应一致 / 储能按秒放电 / 频率环生效 / 潮流收敛 / 方案可用）")
    return 0


if __name__ == "__main__":
    sys.exit(main())