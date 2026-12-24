# Fusion Automation System

[**打开网页版演示（Mock）**](https://fas-mock-demo.onrender.com/) · [下载 Windows 桌面版](https://github.com/Harmonicoscillator101/FusionAutomationSystem/releases)

FAS 是一个面向演示的聚变装置数字孪生系统。当前演示范围收敛为一个示范城市、一个虚拟并网点和多台聚变数字孪生装置。

首页用于启动演示和选择 AI 模式，并显示净出力、城市需求、供电缺口和装置风险。能源网络页面可调整城市用电需求。AI Mission 用于查看 Agent 分析、审批处置方案和回放事件。首页右上角的「使用文档」分别介绍网页端与桌面版。

装置遥测现在包含统一的 `risks` 和 `risk_summary` 字段。风险覆盖撕裂模、密度极限、等离子体压力、热负荷、磁体失超裕度、真空异常，以及托卡马克垂直位移、仿星器磁岛误差和 FRC 平移倾斜/约束性能。当前阈值标记为演示阈值，Agent 通过已有的遥测和 Agent 树工具读取风险值、阈值、状态与证据。

AI Mission 支持 Mock 确定性规则、DeepSeek 和 OpenAI。真实模型读取遥测并提出建议，处置由策略层或操作员复核。

## 本地启动

### Windows 桌面版

从 [GitHub Releases](https://github.com/Harmonicoscillator101/FusionAutomationSystem/releases) 下载 Windows x64 ZIP，解压后双击 `FAS.exe`。系统需要 [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)。应用内置 Python 和本地服务，默认 Mock 演示可离线运行。

如需使用 OpenAI 或 DeepSeek，在应用总览把 Agent 模式切到「真实 AI」，选择服务商与模型，粘贴 API 密钥并点击「验证并启用」。装置登记和日志保存在 `%LOCALAPPDATA%\FusionAutomationSystem`。开发者可在已经建立 `.venv` 的仓库根目录运行 `.\scripts\build-desktop.ps1`，产物位于 `dist/FAS.exe`。

### 网页版

双击 `scripts\start-fas.bat`，或在 PowerShell 中执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start-fas.ps1
```

脚本会自动完成：创建 `.venv`（不存在时）、安装 `requirements.txt`、在没有 `.env` 时从 `.env.example` 复制一份、启动 `127.0.0.1:8000`，并自动打开浏览器。常用参数：`-Mode mock|live`（本次运行强制指定模式）、`-Port 8000`、`-NoBrowser`、`-Reinstall`。macOS/Linux 可使用 `scripts/start-fas.sh`。

### 手动启动

在仓库根目录执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.main:app
```

浏览器打开 [首页](http://127.0.0.1:8000/)、[AI Mission](http://127.0.0.1:8000/mission)、[数字孪生](http://127.0.0.1:8000/digital-twin) 或[能源网络](http://127.0.0.1:8000/network)。

默认无需任何密钥即可按 Mock 模式运行。当前 `requirements.txt` 已包含 DeepSeek 所需的官方 `openai` SDK；真实模型配置见下文。

### 公网演示

在 Python 托管平台安装 `requirements.txt`，设置环境变量 `FAS_PUBLIC_DEMO=1`，再用以下命令启动服务。平台应提供 `PORT` 和 HTTPS 访问地址。

```sh
uvicorn backend.main:app --host 0.0.0.0 --port "$PORT"
```

公网版只运行 Mock。访客在总览或 AI Mission 尝试启用真实 AI 时，会看到 GitHub Releases 的桌面版下载入口。同一服务实例内的访客共享演示状态。

## 演示流程

在总览选择 Mock 或真实 AI 后启动全系统演示。托卡马克循环运行有限脉冲，仿星器保持稳态，FRC 默认按形成、压缩、短时维持、衰减循环运行，可在装置详情切换为稳态。FRC 的 1 演示秒对应 10 仿真毫秒。电网页可在演示运行中修改城市用电需求，初始需求取启动时预计净出力的 95%。

每次采样先更新数字孪生，再汇总装置的 `outputs.net_electric_mwe`。当发电不足时，电力子 Agent 按缺口和库存约束补供城市，页面显示补供后的实际缺口。有余电时优先用余电充库。聚变出力已满足城市需求时，演示还假设有一路独立电源以 0.2 MW 慢充，计入库存恢复功率。充放电按演示秒积分为电量。

每轮库存容量为 6 kWh，初始为 60%，充电和放电功率上限均为 2 MW。这些参数用于在一轮演示中观察库存变化。降至 20% 或耗尽时，电力子 Agent 写入告警，恢复后记录解除。能源网络显示库存变化，AI Mission 可回放补供和告警事件。演示未启动或已结束时，首页和能源网络页面的总功率、需求、缺口和风险均显示横杠。

装置详情的「工况与异常注入」提供该装置适用的模拟信号。FRC 倾斜失稳可在压缩或短时维持阶段注入，每发可注入一次。轻度信号产生待审方案。严重信号由本地规则先启动保护，FRC 提前衰减并暂停下一发，库存按实时缺口与可用容量补供。AI Mission 用同一事件 ID 回放信号、处置、出力变化和人工决策。

装置异常和城市需求变动都会自动进入 AI Mission 的「待人工决策」。操作员可批准建议、选择其他动作或驳回。总览、装置页和电网页会提示待处理事项。真实模型不可用时，审批卡标明 Mock 回退。旧撕裂模场景仍可通过兼容 API 运行。

演示期间新增或删除自建装置后，首页、AI Mission 和能源网络会随采样更新目录与净出力汇总。城市需求仍使用首页已设定的值。打开自建装置的详情页可删除该装置，预置装置用于基础演示。

## 真实 AI 模式

DeepSeek 系统管理 Agent 和 OpenAI 适配器使用同一个审批流程。本机网页和桌面版均可在总览里选择服务商、选择预设模型或输入其他模型 ID，再用 API 密钥验证连接。验证通过后立即启用模型。

界面输入的密钥保存在当前本地服务的内存中。切回 Mock 后仍可沿用当前密钥，也可点击「清除会话密钥」立即删除并回到 Mock。关闭桌面版或重启网页服务时会清除会话密钥。

开发者仍可通过环境变量或 `.env` 预设启动配置。源码版使用仓库根目录，桌面版使用 `%LOCALAPPDATA%\FusionAutomationSystem`。支持 `FAS_AI_OPENAI_API_KEY`、`FAS_AI_DEEPSEEK_API_KEY`，以及默认服务商的通用配置。默认 `FAS_AI_MODE=mock`。

```text
FAS_AI_MODE=live
FAS_AI_PROVIDER=deepseek
FAS_AI_MODEL=deepseek-flash
FAS_AI_BASE_URL=https://api.deepseek.com
FAS_AI_API_KEY=<DeepSeek API key>
```

`FAS_AI_TIMEOUT_SECONDS`、`FAS_AI_MAX_OUTPUT_TOKENS`、`FAS_AI_MIN_CONFIDENCE`、`FAS_AI_MAX_TOOL_ROUNDS`、`FAS_AI_RETRIES`、`FAS_AI_AUTO`、`FAS_AI_AUTO_INTERVAL_SECONDS`、`FAS_AI_POLICY_GUARD` 可选，默认值见 `.env.example`。缺少 key、鉴权失败、超时、限流、结构错误或低置信度时自动回退到 Mock，并在 AI Mission 事件中写入“模型不可用，已使用确定性回退”。

一次真实分析（`POST /api/ai/analyze`）的流程：

- 在同一时点生成一个 `event_id`，读取数字孪生、虚拟并网点与城市缺口；
- 等离子体 → 磁体/热/电力（并行）→ 安全子 Agent 依次分析，只传各自字段和同一个 `event_id`；
- Coordinator 可调用白名单工具（只读遥测、Agent 树、城市供电，以及只登记提案的 `propose_protection`、`trigger_tearing_*`、`record_agent_event`）；
- Coordinator 输出 `observe | warn | protect`；确定性策略层在数字孪生锁内复核装置类型、平顶阶段、已有事件、本轮是否已保护、人工接管和置信度，然后才触发既有撕裂模接口；
- 同一 `event_id` 可在 `/api/demo`、`/api/demo/supply`、`/api/device-agents` 和 AI Mission 回放中追踪；分析记录写入 `.fas-ai-audit.jsonl`（已忽略，不写密钥）；
- `auto_tearing_mode` 可通过 `decision_mode` 选择 `mock` 或 `live`，省略时沿用全局 AI 模式。`FAS_AI_POLICY_GUARD=true` 时策略安全网会复核自动预警和保护的阈值；
- 人工接管（`POST /api/ai/takeover`）后 Agent 仅分析建议、不执行处置；自动场景的人工接管会同时交回确定性 Mock 规则，避免演示卡住。

AI Mission 页面显示当前模式、模型、回退原因、最近分析（decision/confidence/reason/子 Agent 证据/工具调用/策略结果）和最近审计。“系统管理 Agent”控制台里有：

- **启动真实 AI 模式 / 切回 Mock 模式**切换当前服务的 AI 模式。第一次连接或更换模型时，通过「配置服务商和模型」返回总览。
- **运行 Agent 分析**：在手动场景随时触发一次真实/模拟分析；活动演示中还可以“人工接管”。

## 当前接口

| 请求 | 用途 |
| --- | --- |
| `GET /api/demo` | 读取当前全系统演示状态 |
| `POST /api/demo/start` | 启动演示，可提交 `{"demand_mw": 6.2, "scenario": "auto_tearing_mode", "decision_mode": "live"}`。默认场景为 `manual` |
| `GET /api/demo/supply` | 读取单城市供电图数据 |
| `GET /api/demo/storage` | 读取库存容量、电量、比例、充放电功率和告警状态 |
| `POST /api/demo/{run_id}/demand` | 修改当前城市需求，空对象恢复预设 |
| `POST /api/demo/{run_id}/tearing-mode` | 手动注入撕裂模，查询参数 `severity` 可取 `warning` 或 `protection`，默认保护 |
| `POST /api/demo/{run_id}/stop` | 结束演示并清理装置状态 |
| `GET /api/device-agents` | 读取全部装置 Agent 和演示事件 |
| `GET /api/digital-twin/telemetry` | 读取全部数字孪生装置的同一时点遥测 |
| `GET /api/digital-twin/risk-definitions` | 读取全部风险定义和演示阈值，可用 `device_type` 过滤 |
| `GET /api/digital-twin/devices/{id}/risks` | 读取单台装置当前风险、风险摘要和阈值 |
| `GET /api/ai/status` | 读取当前 AI 模式、模型、回退原因、人工接管状态与最近分析 |
| `POST /api/ai/analyze` | 运行一次真实 Agent 分析，可提交 `{"run_id": "...", "device_id": "tokamak-01", "apply": true}` |
| `GET /api/ai/runs` | 读取最近 Agent 分析审计记录，可带 `?limit=20` |
| `POST /api/ai/takeover` | 人工接管或恢复 Agent 处置，提交 `{"run_id": "...", "active": true}` |
| `POST /api/ai/mode` | 切换运行时 AI 模式，提交 `{"mode": "mock"}` 或 `{"mode": "live", "provider": "openai"}`，提供方也可选 `deepseek` |
| `POST /api/ai/connection` | 本机页面验证并启用服务商、模型和会话密钥 |
| `DELETE /api/ai/connection` | 清除当前会话的模型配置并切回 Mock |

`GET /api/demo/supply` 还返回 `storage`，Agent 可通过 `read_city_supply` 读取同一份供电快照。`virtual_grid_point.supply_mw` 是装置净出力汇总，`city.served_mw` 是城市实际获供。`city.generation_deficit_mw` 为补供前的缺口，`city.shortfall_mw` 为补供后的剩余缺口。库存使用 MWh 记录电量，使用 MW 记录余电充入（`fusion_charge_mw`）、模拟慢充（`recovery_mw`）和放电（`discharge_mw`）。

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

当前应用入口启动统一的数字孪生演示时钟，并在后台启动 AI Supervisor；Mock 模式下 Supervisor 不调用模型。`backend/energy/` 中的旧六站运行态、潮流、频率、储能和能源 Agent 代码仍保留作后续研究与测试，但没有挂载到当前应用，也不参与首页或能源网络页面的数据计算。

后续如果需要扩展到多城市或完整电网，再单独设计电站映射、储能调度和潮流接口，避免和单城市演示混用两套状态。

原始设计见 [AI 模型接入方案](docs/ai-model-integration.md)。

## 收尾待办

- [x] **补充撕裂模事件。** 手动轻度上报、手动严重保护与 Mock 自动检测均已接入。
- [x] **接入主动事件与被动事件。** 操作员注入与 Agent 自动检测共用事件记录和回放。
- [x] **提供 Mock 模式和真实 AI 模式。** 首页支持切换 DeepSeek 和 OpenAI。
- [x] **统一构成主义视觉风格。** 首页、数字孪生、AI Mission 和能源网络共用纸白底、墨黑与朱红几何、清晰字级和模块导航。

## 目录

```text
backend/main.py              服务入口和页面路由
backend/digital_twin.py      装置目录、遥测和输入接口
backend/plasma.py            聚变功率和热储能计算
backend/tokamak_pulse.py     托卡马克脉冲状态机
backend/demo.py              全系统演示、城市供电汇总和事件记录
backend/device_agents.py     装置 Agent 与数字孪生采样映射
backend/ai/                  DeepSeek 真实 Agent、工具、策略、编排、审计与路由
backend/energy/              暂未挂载的旧六站能源模型
scripts/start-fas.ps1        Windows 一键启动（建环境、装依赖、起服务、开浏览器）
scripts/start-fas.bat        Windows 双击入口
scripts/start-fas.sh         macOS / Linux 启动脚本
.env.example                 AI 配置模板（Mock/live、DeepSeek 参数占位符）
web/index.html               首页演示控制台
web/mission.html             AI Mission 装置 Agent 页面
web/digital-twin.html        数字孪生目录与详情页
web/energy.html              能源网络供电图页面
web/network.html             能源网络供电图兼容入口
web/static/supply/           单城市供电图样式和轮询脚本
web/static/module-nav.css    所有模块页共用的“模块导航”样式
```

## 许可证

项目代码采用 [MIT License](LICENSE)。第三方组件及数据保留各自的许可证。桌面分发包附带第三方许可与来源说明。
