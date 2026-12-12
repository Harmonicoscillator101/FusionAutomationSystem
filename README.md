# Fusion Automation System

面向未来聚变电站与城市能源网络的协同运行演示。首页负责演示启停、能源概览与系统指标。AI Mission 集中展示实时 Agent、任务方案、风险说明、人工审批和执行结果。

## 本地启动

安装 Python 3.12 或更新版本，在仓库根目录执行以下 PowerShell 命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.main:app
```

浏览器打开 [首页](http://127.0.0.1:8000/)。[健康检查](http://127.0.0.1:8000/health) 返回服务状态。依赖安装后，服务可离线运行。

## 首页运行与能源概览

首页从数字孪生目录列出所有装置。启动前和停止后，功率、需求、缺口和风险显示为横杠。运行中，托卡马克循环运行有限脉冲，仿星器和 FRC 采用稳态示例工况。城市用电需求可手动输入 MW，也可使用预设。启动时预设取当前装置设定下预计总净出力的 95%，托卡马克采用平顶工况，净出力按毛功率的 90% 折算。运行中可点击「更新需求」切换模式或修改数值，此时应用预设取该时刻总净出力的 95%。已应用的需求在下次更新前保持固定，功率图保留需求变化的时间点。装置保护触发时，首页风险指标随同一轮演示状态更新。

全系统接口为 `GET /api/demo`、`POST /api/demo/start`、`POST /api/demo/{run_id}/demand` 与 `POST /api/demo/{run_id}/stop`。启动或更新需求时可提交 `{"demand_mw":6.2}` 手动指定，提交空对象使用预设，启动也接受空请求。一次演示由同一个服务进程维护，跨页共用 `run_id`。演示期间托卡马克启停由全系统控制，数字孪生仍可查看和修改适用工况。

## AI Mission 装置协作

从 [任务与方案](http://127.0.0.1:8000/mission?view=tasks) 提交装置改参或托卡马克脉冲启停需求，在 [审批与执行](http://127.0.0.1:8000/mission?view=approval) 核对方案。原 `/governance` 地址转到审批页。预览使用数字孪生的状态副本。改参选项包括按目标调整、适用时的渐进调整和保持当前设定。系统按目标匹配或参数改动幅度推荐方案，仅供演示。

人工批准后，演示服务在同一个锁内重新核对版本、运行阶段、演示上下文和保护状态，复用已有装置命令更新模型。过期或状态变化的方案需重新生成。重复批准同一方案返回已有结果，不重复执行。执行前后同时保留设定值、实际工况和模型输出，托卡马克仍按原脉冲时序变化。

全电网调度可选择 5 到 10 座电站，读取 `GET /api/network?stations=5` 对应的数字孪生快照，比较全网当前出力、仅计稳态装置、单站退出三个情景与目标的差额。网络模块按各站上网比例折算，首页演示仍使用统一的 90% 系数，两处功率可能不同。电网调度下发接口尚未接入，草稿只能查看、导出或驳回，不会修改城市负荷和装置设定。

任务和决定由单个服务进程保存，刷新页面可恢复，重启清空。最多保存 200 条任务，装置方案有效期五分钟。详细演示和接口见 [统一 AI 模块](docs/ai-mission-decisions.md)。

打开 [AI Mission](http://127.0.0.1:8000/mission)，选择要监控的装置。每台装置都有独立的等离子体 Agent，它汇总同一帧数字孪生的实际工况及四个子 Agent 的状态。

| Agent | 监控值 |
| --- | --- |
| 等离子体 Agent | 当前阶段、实际燃料、中心电子密度、聚变功率、中子功率 |
| 磁体子 Agent | 该类型适用的静态平衡磁场、电流或场周期参数，以及撕裂模演示信号 |
| 热子 Agent | 实际电子和离子温度、等离子体热储能 |
| 电力子 Agent | 装置毛电功率、热电转换假设、适用时的脉冲累计毛电量 |
| 安全子 Agent | 演示保护事件和点火锁定状态 |

全系统演示期间，可选择处于平顶的任意托卡马克注入一次撕裂模演示事件。磁体子 Agent 接收信号，安全子 Agent 触发模拟保护并锁定再次点火，等离子体 Agent 持续跟踪该装置工况。示例保护在 3 演示秒内降低出力到零。其他装置继续运行。侧栏可以切换装置，事件区可以按步回放、自动播放或导出该装置的 JSON 记录。回放读取事件发生时保存的阶段、实际温度和密度、毛电功率和点火锁定状态。

`GET /api/device-agents` 返回同一采样时点的全部 Agent 状态和当前演示事件，`GET /api/device-agents/{id}` 返回单台装置的 Agent 树。每棵树包含装置标识、数字孪生采样时间 `sampled_at`、工况版本 `revision`、运行阶段 `phase`，以及 `plasma.children` 中各子 Agent 的独立 ID、父级 ID、状态和带单位字段名的参数。目录中的 `agent_url` 指向单台装置接口。演示故障指令使用 `POST /api/device-agents/{id}/tearing-mode?run_id=…`。

## 装置数字孪生

打开 [数字孪生](http://127.0.0.1:8000/digital-twin)，从装置目录选择详情页或展开「新增聚变装置」。选择托卡马克、仿星器或场反位形，按需填写名称、燃料、中心电子温度、中心离子温度和中心电子密度。留空字段采用该类型的预设。三种类型分别使用 MAST、W7-X 和 Solov’ev 平衡几何，每台装置独立保存工况。详情页提供三维磁面、可移动剖面、分布图和燃料功率比较。

自建装置的名称、类型和创建时设定保存在本机 `.fas-devices.json`，可用 `FAS_DEVICE_REGISTRY` 指定备用路径。详情页后续改参、脉冲状态和演示记录保存在服务进程内。全系统演示运行中新增装置时，下一次采样将其并入当前虚拟母线，既定模拟负荷保持固定。

托卡马克采用 FreeGS MAST 算例及归一化极向磁通。仿星器采用 DESC W7-X 最终平衡，按归一化环向磁通 `s = ρ²` 计算磁通壳层体积。仿星器的 R–Z 剖面按环向角采样，每 72° 重复，X–Y 剖面取三维磁面与水平面的交线。几何来源随数据保存。 [DESC W7-X 样例](https://github.com/PlasmaControl/DESC/blob/7502abe5f90ab04e2555b687222ace6369b8a6cf/desc/examples/W7-X_output.h5)

场反位形采用轴对称、零环向磁场的 Solov’ev 椭球平衡。归一化极向磁通为 `s = 1 − 4u(1 − u − v²)`，其中 `u = (R/Rₛ)²`、`v = Z/Zₛ`。磁轴环上 `s = 0`，分离面上 `s = 1`。分离面半径 0.40 m、全长 2.00 m、俘获极向磁通 6.0 mWb 取自 Roche 等文献图 4 对应的 C-2W 模拟算例尺度。纵剖面显示磁轴环及端部 X 点，X–Y 端视剖面随轴向位置变化。 [解析式 (1)–(2)](https://arxiv.org/abs/2507.04596) · [C-2W 模拟算例](https://doi.org/10.1038/s41467-025-58849-5)

各类装置使用同样的示例温度、密度与电子热扩散系数剖面。调参会重算功率和热储能，平衡几何保持静态。功率比较使用等数混合与电中性约束，按 Bosch–Hale 主反应率做体积分，并假设主反应能量全回收、热电转换效率为 35%。各装置的燃料工况和功率均为演示估算。 [Bosch–Hale 反应率](https://doi.org/10.1088/0029-5515/32/4/I07)

三份几何数据均已随项目保存。需要重新导出时，从仓库根目录运行以下命令。

- MAST 在单独的 Python 3.12 环境中安装 `freegs==0.8.2`、`numpy==1.26.4` 和 `scipy==1.16.3`，然后运行 `python scripts/export_mast_geometry.py`。
- W7-X 在单独的 Python 3.12 环境中安装 `h5py==3.16.0`、`numpy==2.5.5` 和 `scipy==1.18.1`，下载上方固定版本的 DESC HDF5 文件后运行 `python scripts/export_w7x_geometry.py 路径/W7-X_output.h5`。脚本校验原文件哈希，再导出一个场周期内的磁面及全环 100 个等磁通壳层体积。
- FRC 运行 `python scripts/export_frc_geometry.py`。脚本使用 Python 标准库采样磁面，并对 100 个等磁通壳层积分。

## 数字孪生参数接口

| 请求 | 用途 |
| --- | --- |
| `GET /api/digital-twin/devices` | 列出装置及模型是否已接入，`model: null` 表示待接入 |
| `GET /api/digital-twin/device-types` | 列出三种可创建设备类型、默认输入和参数校验规则 |
| `POST /api/digital-twin/devices` | 按 `type` 创建装置，可选填 `name` 和部分 `inputs`，返回 HTTP 201 和设备快照 |
| `GET /api/digital-twin/devices/{id}` | 读取输入、计算输出、版本号和更新时间 |
| `GET /api/digital-twin/devices/{id}/stream` | 订阅单台装置的实时 SSE 状态 |
| `GET /api/digital-twin/telemetry` | 一次读取全部装置的同一时点状态 |
| `GET /api/digital-twin/telemetry/stream` | 订阅全部装置的实时 SSE 状态，后续采样包含新增装置 |
| `PATCH /api/digital-twin/devices/{id}/inputs` | 更新部分输入，返回重新计算后的完整状态 |
| `POST /api/digital-twin/devices/{id}/pulse/start` | 启动托卡马克脉冲，返回运行状态 |
| `POST /api/digital-twin/devices/{id}/pulse/stop` | 提前进入降功率阶段，返回运行状态 |

可更新的输入包括 `fuel`（`dt` 或 `dhe3`）、`te` 和 `ti`（中心温度，2–80 keV）、`ne`（中心电子密度，2–30，单位为 10¹⁹ m⁻³）。脚本可以一次提交多个字段，全部校验通过后才生效。输出包括主反应速率、聚变功率、中子功率、毛电功率、热储能及两种燃料的对比。电子温度影响热储能，热反应率使用离子温度。

以下 PowerShell 示例把场反位形 01 的中心离子温度和电子密度一次改为 25 keV 与 16 × 10¹⁹ m⁻³。

```powershell
$device = 'http://127.0.0.1:8000/api/digital-twin/devices/frc-01'
Invoke-RestMethod "$device/inputs" -Method Patch -ContentType 'application/json' -Body '{"ti":25,"ne":16}'
Invoke-RestMethod $device
```

页面和脚本共享服务端状态。详情页每秒检查一次更新，便于观察脚本施加的参数阶跃。状态保存在本地服务进程内，刷新页面可恢复该装置的当前工况，重启服务恢复默认值。

目录为每台装置返回 `state_url`、`stream_url` 和静态平衡数据地址 `geometry_url`。新增接口接受例如 `{"type":"stellarator","name":"仿星器试验机","inputs":{"ti":22}}`，其余字段使用预设。状态流建立后立即收到第一帧，之后约每 0.5 秒收到一条 `telemetry` 事件。每帧含 UTC 采样时间 `sampled_at`、装置 ID、类型、设定工况 `inputs`、实际工况 `actual_inputs`、运行阶段 `phase`、输出 `outputs` 和可选的演示状态 `demo`。托卡马克的 `pulse` 还提供脉冲计时与累计毛电量，完整曲线可从单台装置的当前状态读取。重新连接会收到最新快照。电网可用同一批次中的 `outputs.gross_electric_mwe` 作为装置毛电功率，经电站层换算为并网净出力。AI Mission 实时协作的 Agent 使用同一套装置采样逻辑。

## 托卡马克脉冲

两台托卡马克独立运行。启动前待机，默认脉冲按以下时序推进。下表使用演示时钟。真实实验的放电、聚变反应和并网净发电各自采用实测时标。当前模型以假想电站工况估算毛电输出。

| 阶段 | 启动后时间 | 工况 |
| --- | --- | --- |
| 升温增密 | 0–10 s | 温度和密度平滑接近目标值，按实际工况计算瞬时功率 |
| 平顶 | 10–40 s | 保持目标工况，并响应新的温度与密度设定 |
| 降功率 | 40–50 s | 从当前工况平滑衰减，密度与聚变输出最终归零 |
| 冷却间隔 | 50–65 s | 聚变功率、毛电功率和等离子体热储能为零 |

提前结束会立即进入 10 秒降功率阶段，随后冷却 15 秒。冷却结束后，可手动启动新的脉冲。升温和平顶阶段调整温度或密度时，从当前值重新平滑过渡，过渡时间至少 3 秒。进入降功率后调整的温度和密度用于下次脉冲。燃料可以在待机、冷却或脉冲完成时设定。阶段不允许的启停或换燃料请求返回 HTTP 409。

托卡马克的 `inputs` 是设定值，`outputs` 是模型估算的瞬时输出。 `pulse` 包含阶段、阶段剩余时间、实际工况 `actual_inputs`、累计演示毛电量 `gross_energy_mwh` 和以演示秒与 MWe 表示的功率历史 `power_history`。无等离子体时实际温度为 `null`。 `time_basis` 为 `demo_seconds`，累计毛电量按 0.25 演示秒的功率采样积分，页面以 kWh 显示。服务端时钟独立于网页刷新，`revision` 随指令或设定更新。

温度和电子密度剖面使用同一帧的实际工况，三维切口与二维剖面在每个脉冲内共用固定色标。温度色标以 1 keV 为下限，密度色标以零为下限，上限取点火时对应的中心设定值，由 `profile_reference` 返回。图例显示当前演示时刻与磁轴数值，超过上限的区域显示最高颜色。电子热扩散系数仍使用静态示例剖面。

本模型使用静态 MAST 磁面和预设脉冲包络。冷却是再启动前的等待间隔。全系统演示通过预设事件缩短降功率阶段。热转换滞后、壁材蓄热和磁岛演化属于更高保真模型。现有输入范围用于校验演示设定，装置运行阈值需要按各装置和诊断量另行定义。

## 当前目录

```text
backend/main.py      服务入口、页面路由和统一 404
backend/digital_twin.py  装置目录与输入输出接口
backend/plasma.py       共用的聚变功率与热储能计算
backend/tokamak_pulse.py 托卡马克脉冲、实际工况与发电量积分
backend/demo.py          全系统演示、功率概览和装置事件
backend/device_agents.py 装置 Agent 与数字孪生采样映射
backend/ai_mission.py    无副作用方案预览、演示审批与装置执行适配
backend/energy/          电站配置、上网功率计算和网络快照
web/index.html       首页与功能导航
web/mission.html     AI Mission 页面
web/static/mission/ AI Mission 样式、交互和模拟引擎
web/digital-twin.html   装置目录与详情
web/static/tokamak/    MAST 平衡数据、托卡马克视图及共用交互
web/static/stellarator/ W7-X 平衡数据及仿星器视图
web/static/frc/         Solov’ev 解析平衡数据及场反位形视图
web/404.html         未开放页面
web/static/base.css  首页和 404 的基础样式
```

## 后续接入

- **AI Mission**（`/mission`）统一承担装置监控、多方案、风险说明与审批。电网任务的正式方案评估、执行及部分失败处理契约仍待提供。
- **能源模块**（`/network`、`/energy`）接入电站、储能和城市负荷状态，以及能源调度结果。
- **装置仿真**（`/digital-twin`）提供已接入的三类简化模型，后续由负责人完善物理约束、真实诊断指标和工程策略。

## 开发测试

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v
```

前端交互单元测试使用 Node.js 26 的内置测试工具，执行 `node --test tests/decisions.test.mjs`。运行网页无需安装 Node.js。
