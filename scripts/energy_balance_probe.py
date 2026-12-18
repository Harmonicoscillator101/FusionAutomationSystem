"""打印能源网络的关键实测数字（当前运行态 + 参考工况），供说明文档/答辩引用。

用法（仓库根目录）：
    .\\.venv\\Scripts\\python.exe scripts\\energy_balance_probe.py

输出与 `GET /api/energy/agent` 里的 `health` 字段同源（都调用 runtime.health()），
文档里写弃电、最高负载支路、SOC 回满时间之前先跑一遍这个脚本，避免手写数字漂移。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.energy import runtime  # noqa: E402
from backend.energy.routes import current_device_measurements  # noqa: E402


def main() -> None:
    runtime._reset_for_tests()
    measurements = current_device_measurements()
    gross = {device_id: row["gross_mw"] for device_id, row in measurements.items()}
    phases = {device_id: row["phase"] for device_id, row in measurements.items() if row["phase"]}
    aux = {device_id: row.get("aux_mw", 0.0) for device_id, row in measurements.items()}
    now = time.monotonic()
    for index in range(8):  # 推进 8 拍（4 秒），等运行态稳定后再取数
        runtime.step(now + index * runtime.TICK_SECONDS, gross, phases, aux)
    health = runtime.health()
    health["device_gross_now_mw"] = {key: round(value, 4) for key, value in gross.items()}
    health["device_phase_now"] = phases
    print(json.dumps(health, ensure_ascii=False, indent=2))
    runtime._reset_for_tests()


if __name__ == "__main__":
    main()