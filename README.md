# Fusion Automation System

FAS 是一个面向演示的聚变装置数字孪生系统。当前演示范围收敛为一个示范城市、一个虚拟并网点和多台聚变数字孪生装置。

首页负责启动和结束全系统演示，设置城市用电需求，显示总净出力、城市需求、供电缺口和装置风险。AI Mission 负责装置层 Agent。能源网络页面展示“装置 → 虚拟并网点 → 城市负荷”的供电关系。

## 本地启动

在仓库根目录执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.main:app
```

浏览器打开 [首页](http://127.0.0.1:8000/)、[AI Mission](http://127.0.0.1:8000/mission)、[数字孪生](http://127.0.0.1:8000/digital-twin) 或[能源网络](http://127.0.0.1:8000/network)。

## 演示流程

启动首页的全系统演示后，托卡马克循环运行有限脉冲，仿星器和场反位形保持稳态示例工况。城市需求可以手动输入，也可以使用预设。预设取启动时按装置设定估算的总净出力的 95%，需求在下次主动更新前保持不变。

每次采样先更新数字孪生，再汇总装置的 `outputs.net_electric_mwe`。因此功率、需求和缺口使用同一套数据。演示未启动或已结束时，首页和能源网络页面的总功率、需求、缺口和风险均显示横杠。

AI Mission 中每台装置由等离子体 Agent 统筹磁体、热、电力和安全子 Agent。首页默认选择「手动触发」。托卡马克进入平顶后，可在 AI Mission 触发轻度或严重撕裂模。轻度异常上报后观察 5 演示秒，期间保持工况，也可以升级为严重异常。严重异常触发保护降功率并锁定后续脉冲。每轮可触发一次保护，其他装置继续运行。

首页选择「撕裂模逐步加重（Mock）」时，托卡马克 01 平顶后的归一化演示信号在 6 秒内从 0 升至 1。信号达到 0.35 时自动上报预警，达到 0.70 并持续至少 1 演示秒后自动保护。阈值用于演示流程。AI Mission 回放会标记事件由操作员触发或由 Agent 自动检测。

演示期间新增或删除自建装置后，首页、AI Mission 和能源网络会随采样更新目录与净出力汇总。城市需求仍使用首页已设定的值。打开自建装置的详情页可删除该装置，预置装置用于基础演示。

## 当前接口

| 请求 | 用途 |
| --- | --- |
| `GET /api/demo` | 读取当前全系统演示状态 |
| `POST /api/demo/start` | 启动演示，可提交 `{"demand_mw": 6.2, "scenario": "auto_tearing_mode"}`。默认场景为 `manual` |
| `GET /api/demo/supply` | 读取单城市供电图数据 |
| `POST /api/demo/{run_id}/demand` | 修改当前城市需求，空对象恢复预设 |
| `POST /api/demo/{run_id}/tearing-mode` | 手动注入撕裂模，查询参数 `severity` 可取 `warning` 或 `protection`，默认保护 |
| `POST /api/demo/{run_id}/stop` | 结束演示并清理装置状态 |
| `GET /api/device-agents` | 读取全部装置 Agent 和演示事件 |
| `GET /api/digital-twin/telemetry` | 读取全部数字孪生装置的同一时点遥测 |

`GET /api/demo/supply` 返回 `devices`、`virtual_grid_point`、`city` 和 `risk`。`devices[].net_mwe` 是装置实时净出力，`virtual_grid_point.supply_mw` 是城市可用供电功率，`city.shortfall_mw` 是供电缺口。

## 装置接口

数字孪生支持托卡马克、仿星器和场反位形。用户可以通过数字孪生页面新增装置，也可以使用以下接口：

- `GET /api/digital-twin/devices`
- `GET /api/digital-twin/device-types`
- `POST /api/digital-twin/devices`
- `GET /api/digital-twin/devices/{id}`
- `DELETE /api/digital-twin/devices/{id}`（仅自建装置，成功返回 204）
- `PATCH /api/digital-twin/devices/{id}/inputs`
- `GET /api/digital-twin/devices/{id}/stream`

装置输出包含聚变功率、毛电功率、厂用电、净电功率和热储能。托卡马克输出还包含脉冲阶段、实际工况和累计脉冲能量。

## 模块边界

当前应用入口只启动统一的数字孪生演示时钟。`backend/energy/` 中的旧六站运行态、潮流、频率、储能和能源 Agent 代码仍保留作后续研究与测试，但没有挂载到当前应用，也不参与首页或能源网络页面的数据计算。

后续如果需要扩展到多城市或完整电网，再单独设计电站映射、储能调度和潮流接口，避免和单城市演示混用两套状态。

真正 AI 模型接入的配置、OpenAI / DeepSeek 示例、插件工具白名单和子 Agent 分发方案见 [AI 模型接入方案](docs/ai-model-integration.md)。

## 收尾待办

- [x] **补充撕裂模事件。** 手动轻度上报、手动严重保护与 Mock 自动检测均已接入。
- [x] **接入主动事件与被动事件。** 操作员注入与 Agent 自动检测共用事件记录和回放。
- [ ] **提供 Mock 模式和正式 AI 模式。** 接入方案已完成，仍需实现 provider、工具白名单和模式切换代码。
- [ ] **统一构成主义视觉风格。** 将几何构图、对比色和字体层级统一到首页、数字孪生、AI Mission 和能源网络。

## 目录

```text
backend/main.py              服务入口和页面路由
backend/digital_twin.py      装置目录、遥测和输入接口
backend/plasma.py            聚变功率和热储能计算
backend/tokamak_pulse.py     托卡马克脉冲状态机
backend/demo.py              全系统演示、城市供电汇总和事件记录
backend/device_agents.py     装置 Agent 与数字孪生采样映射
backend/energy/              暂未挂载的旧六站能源模型
web/index.html               首页演示控制台
web/mission.html             AI Mission 装置 Agent 页面
web/digital-twin.html        数字孪生目录与详情页
web/energy.html              能源网络供电图页面
web/network.html             能源网络供电图兼容入口
web/static/supply/           单城市供电图样式和轮询脚本
```
