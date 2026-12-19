# Fusion Automation System

面向未来聚变电站与单城市能源网络的协同运行演示。当前演示范围为一个城市（示范城市）、一个虚拟并网点与多台聚变数字孪生装置。首页负责演示启停、需求设置、供电缺口与装置风险，AI Mission 负责单台装置的等离子体 Agent 与四个子 Agent 协作，能源网络页展示“装置 → 虚拟并网点 → 城市负荷”供电图。

## 本地启动

安装 Python 3.12 或更新版本，在仓库根目录执行以下 PowerShell 命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.main:app
```

浏览器打开 [首页](http://127.0.0.1:8000/)。[健康检查](http://127.0.0.1:8000/health) 返回服务状态。依赖安装后，服务可离线运行。

## 首页运行与能源概览

首页从数字孪生目录列出所有装置，包括用户新增的装置。每次采样先更新各装置工况，再由电网层直接汇总数字孪生上报的实时净出力 `net_electric_mwe`，形成虚拟并网点的城市可用供电功率。启动前和停止后，总净出力、城市用电需求、供电缺口和装置风险显示为横杠。运行中，托卡马克循环运行有限脉冲，仿星器和 FRC 采用稳态示例工况。城市用电需求统一在首页设置，可手动输入 0–1000 MW，也可使用预设。启动时预设取当前装置设定下预计总净出力的 95%（按毛电功率扣除堆型回环比例；托卡马克按平顶工况估算）。运行中可点击「更新需求」切换模式或修改数值，此时应用预设取该时刻总净出力的 95%。已应用的需求在下次主动更新前保持固定，功率图保留需求变化的时间点。装置保护触发时，首页风险指标与 AI Mission 的撕裂模事件保持同一事件摘要。

全系统接口为 `GET /api/demo`、`POST /api/demo/start`、`GET /api/demo/supply`、`POST /api/demo/{run_id}/demand` 与 `POST /api/demo/{run_id}/stop`。启动或更新需求时可提交 `{"demand_mw":6.2}` 手动指定，提交空对象使用预设，启动也接受空请求；`demand_mw` 必须在 0–1000 MW 之间。一次演示由同一个服务进程维护，跨页共用 `run_id`。演示期间托卡马克启停由全系统控制，数字孪生仍可查看和修改适用工况。

## AI Mission 装置协作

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

自建装置的名称、类型和创建时设定保存在本机 `.fas-devices.json`，可用 `FAS_DEVICE_REGISTRY` 指定备用路径。详情页后续改参、脉冲状态和演示记录保存在服务进程内。全系统演示运行中新增装置时，下一次采样将其并入当前虚拟并网点，既定模拟负荷保持固定。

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

目录为每台装置返回 `state_url`、`stream_url` 和静态平衡数据地址 `geometry_url`。新增接口接受例如 `{"type":"stellarator","name":"仿星器试验机","inputs":{"ti":22}}`，其余字段使用预设。状态流建立后立即收到第一帧，之后约每 0.5 秒收到一条 `telemetry` 事件。每帧含 UTC 采样时间 `sampled_at`、装置 ID、类型、设定工况 `inputs`、实际工况 `actual_inputs`、运行阶段 `phase`、输出 `outputs` 和可选的演示状态 `demo`。托卡马克的 `pulse` 还提供脉冲计时与累计毛电量，完整曲线可从单台装置的当前状态读取。重新连接会收到最新快照。电网层直接读取同一批次中的 `outputs.net_electric_mwe` 作为装置实时净出力，汇总为虚拟并网点的城市可用供电功率。AI Mission 实时协作的 Agent 使用同一套装置采样逻辑。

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

## 能源网络与电网拓扑

当前演示页 `/energy` 与 `/network` 共用同一张供电图：左侧列出全部聚变数字孪生装置及其实时净出力，中间为虚拟并网点汇总的城市可用供电功率，右侧为示范城市负荷、城市需求与供电缺口。页面从 `GET /api/demo/supply` 轮询数据，未启动演示时城市需求与缺口显示横杠。多站拓扑、潮流与频率求解、储能切档、能源统筹 Agent 和多方案调参审批留待后续扩展。

以下旧六站能源后端（`backend/energy/`）仍保留在仓库中供后续扩展与既有测试使用；它包含按六座电站并网的运行态、按**迭代直流潮流**解算潮流与缺电、以及单区域摆动方程计算频率与惯量的实现。当前首页总净出力直接汇总数字孪生实时净出力，不再依赖这些六站接口。

### 接口清单

| 请求 | 参数 | 响应键 | 用途 |
| --- | --- | --- | --- |
| `GET /api/network` | `stations`（5–6，默认 5） | `query`、`devices`（含 `gross_mw`、`phase`）、`unassigned_devices`、`network`（`stations[].gross_mw/aux_mw/phase`、`totals.aux_mw`）、`totals`、`balance`（含 `demo` 会话信息）、`updated_at` | 站级汇总快照，`balance` 为运行态全量；`aux_mw` 是装置自用（回环）功率；`unassigned_devices` 列出已注册但未挂接任何站点的装置（不会被静默吞掉）；`balance.demo` 给出 `run_id / active / elapsed_seconds` |
| `GET /api/energy/events` | `limit`（1–60，默认 20） | `events[]`（`time_seconds`、`kind`、`station_id`、`device_id`、`text`、`severity`）、`active[]`、`demo` | 能源侧最近事件（注入 + 站级告警升降），供其他页面或外部脚本读取；若全系统演示正在运行，同一批事件也会写入 `/api/device-agents` 的事件流（`actor` 为“能源子 Agent”） |
| `GET /api/network/lines` | 无 | `tick_seconds`、`solver`、`pool`、`nodes`、`lines`、`totals` | 网架拓扑、每条线路潮流与各站受送电，供 `/network` 绘图；`solver` 给出迭代次数、残差与独立回路数 |
| `GET /api/network/stations` | 无 | `id`、`name`、`city`、`label`、`net_fraction`、`storage_power_mw`、`storage_energy_mwh`、`devices` | 六座电站的静态配置（储能功率为铭牌，容量按当前档位折算） |
| `GET /api/network/storage-profile` | 无 | `profile`、`label`、`hours`、`options[]` | 当前储能时长档位（`demo30` 0.5 h / `real2h` 2 h） |
| `POST /api/network/storage-profile` | `profile` | 同上 | 切换档位；只改容量、不改 SOC 比例，非法档位返回 422 |
| `GET /api/plan` | `stations`（5–6，默认 6） | `headline`、`max_level`、`stages[]`（`pre`/`during`/`post`）、`apply_policy`、`generated_at` | 三段式处置方案，每条 `item` 含 `severity`、`text`、`evidence` |
| `POST /api/inject` | `kind`、`station`、`device`、`duration_seconds`（5–120，默认 20）、`magnitude`（0.05–0.95，可选） | `id`、`kind`、`station`、`device`、`duration_seconds`、`magnitude`、`expires_at_seconds`、`outcome` | 注入一次扰动；同站同类事件替换旧事件，同站不同类事件可并存，活跃事件上限 3，超出返回 HTTP 409 |
| `GET /api/inject` | 无 | `events[]`，每项含 `id`、`kind`、`station_id`、`device_id`、`remaining_seconds`、`magnitude` | 读取当前未过期的扰动 |
| `GET /api/energy/agent` | 无 | `thresholds`、`baseline_source`、`health`、`pending`、`last_result`、`advisories`、`auto_shed`、`stations`、`devices`、`agents` | 能源侧分层 Agent 全量状态；`health` 为代码实时算出的关键数字（当前弃电 `curtailed_mw`、最高负载支路 `max_loading_line / max_loading`、最低 SOC 与回满时间 `soc_min / soc_charge_eta_seconds`，以及 `reference` 参考工况两组口径的弃电与最高负载），文档与答辩引用实测数字时以此为准 |
| `POST /api/energy/request` | `station`、`device`、`direction`（`raise`/`lower`）、`change_percent`（5–50） | 需求对象（`id`、`baseline`、`options[3]`、`recommended`） | 类型①：生成 A/B/C 三方案；同一时刻只保留 1 条待批准需求，已有待批准需求时返回 HTTP 409（不静默覆盖） |
| `POST /api/energy/request/{id}/approve` | `option_id`（A/B/C） | 调参结果（`before_gross_mw`、`after_gross_mw`、`delta_mw`、`message`） | 批准方案并真正 PATCH 装置参数；批准前校验当前装置参数是否仍等于需求提交时的基线，不一致（基线已变）返回 HTTP 409 并作废该需求，不覆盖现有参数 |
| `POST /api/energy/request/{id}/reject` | 无 | 否决结果 | 否决待批准需求，不改参数 |
| `POST /api/energy/signal` | 自由 JSON（`device.inputs` / `device.fault` / `load` / `line` / `storage` / `fuel_interrupt`，可组合） | 异常上报对象（`findings`、`autonomous`、`suggested_action`、`threshold`、`applied`） | 类型②：阈值判定与先斩后奏；`/energy` 顶部“故障注入”按钮（已统一走 `/api/energy/signal`）与自由 JSON 都走此接口；装置参数判级与二级回退统一相对**设计基线（出厂默认参数，`baseline_source="design_defaults"`）**，不取上次注入后的运行值；`device.fault` 与 `device.inputs` 不能同时给（同时给返回 HTTP 422），避免 inputs 被静默丢弃；一级异常给出可批准方案（含 `storage` 退出时的预切负荷方案），二级先斩后奏 |
| `POST /api/energy/advisory/{id}/approve` | 无 | 执行结果 | 批准并执行一级异常方案；异常已结束则标记 `expired` 并返回 HTTP 422；`revert_device` 在参数已被他处修改时标记 `superseded` |
| `POST /api/energy/advisory/{id}/dismiss` | 无 | 忽略结果 | 忽略该方案，不执行动作 |
| `POST /api/energy/reset-demo` | 无 | `status`、`message`、`devices`（各装置复位后的 `inputs` 与 `gross_mw`）、`pulses_stopped`（被停止脉冲的装置 id）、`warnings`（如总演示仍在运行） | 演示归零：清空事件、自动切负荷、待批准需求与异常上报；停止全部装置脉冲状态机（`pulse=None`、`phase=idle`）并清外部故障，装置参数回设计基线，SOC 回 0.9，归零后立即推进一拍（无 health/stations 空窗），演示重新计时（`/energy` 顶部“演示归零”按钮） |

扰动类型见 `backend/energy/events.py` 的 `EVENT_KINDS`：`device_trip`、`storage_fault`、`line_limit`、`load_surge`、`fuel_interrupt`；未填 `magnitude` 时取 `DEFAULT_MAGNITUDE`。以上五个接口都注册在 `backend/energy/routes.py` 的 `router` 里，请求体由 `InjectRequest` 的 `Field` 约束（`extra="forbid"`），校验失败返回 HTTP 422。

### 字段与阈值表

线路对象由 `backend/energy/grid.py` 的 `Line` 与 `settle()` 给出，必需字段为 `a`、`b`（两端节点 id，`pool` 表示上级电网）、`capacity_mw`（容量）、`x_pu`（相对电抗）、`flow_mw`（带符号潮流）、`magnitude_mw`（潮流绝对值）、`loading`（负载率 = 绝对值 / 容量）；另附 `from`、`to`（功率实际流向）与 `overloaded`（`loading > 1.0`）。

网架共 7 个节点（上级电网 pool + 6 座电站）、7 条支路，含一条“成都—武汉”联络线，独立回路数为 1：因此 `settle()` 必须迭代求解，潮流按阻抗分配而不是按子树求和。实现为 Gauss-Seidel 解 `B′θ = P`（`θ_pool = 0` 作平衡节点），收敛阈值 1e-6，最多 400 次；返回 `method`、`iterations`、`converged`、`residual_mw` 与 `loop_count`，`/api/network/lines` 的 `solver` 与 `/api/network` 响应里 `balance.totals` 的 `grid_iterations / grid_residual_mw / grid_loops` 都直接来自这里。

容量只标不反馈：`capacity_mw` 用于算负载率与标红，不反过来限流、不触发切负荷（见"已知限制"）。为避免无扰动时线路就顶红，武汉—合肥（08-02）与合肥—宁波（02-01）两条受电通道容量按 1.4 MW 给定。实测（`scripts/energy_balance_probe.py` 或 `GET /api/energy/agent` 的 `health`）：参考工况（四台装置按 D–T 基准 8/15/12 平顶出力）下弃电 1.577 MW（负荷谷时 elapsed=0 s）/ 0.921 MW（负荷峰时 elapsed=21600 s），最高负载支路为武汉—深圳 0.448；当前运行工况（两台托卡马克待机、仅仿星器 5.619 MW 与 FRC 0.114 MW 并网）弃电约 0.10–0.11 MW，最高负载支路为成都—武汉约 0.63。只有叠加负荷突增或通道受限才会出现红色超载，语义上更像“真的出事了”。

站点对象由 `backend/energy/runtime.py` 的 `snapshot()` 给出：`id`、`name`、`city`、`level`、`soc`、`storage_power_mw`、`storage_energy_mwh`、`exhausted`、`dwell_seconds`、`net_mw`、`demand_mw`、`shortfall_mw`、`delivered_mw`、`actions`、`recent_events`、`active_events`、`import_mw`、`export_mw`、`unmet_mw`。

快照另含 `frequency`（`hz`、`rocof_hz_s`、`inertia_h`、`base_mva`、`nadir_hz`、`imbalance_mw`、`governor_mw`、`ffr_mw`、`agc_mw`、`level`、`reasons`）与 `storage_profile`（`profile`、`label`、`hours`）。`totals.max_level` 取“站点等级 + 频率等级”的最大值，两套判定各自保留自己的理由，不混成一个数。

储能功率是铭牌、能量按档位折算：`station.storage_power_mw` 写在 `sites.py`（负荷的 30%），容量 = 功率 × 档位时长，默认 `demo30`（0.5 h，成都 1.08 MW / 0.54 MWh），可一键切到 `real2h`（2 h / 2.16 MWh）。切换只改容量不改 SOC 比例，因此不会凭空造出或吃掉电量；已经锁存的 `exhausted` 会按新容量重算。放电按 `delivered × dt/3600 / capacity` 扣能量；缺口消失后按额定功率的一半、0.93 效率回充；SOC 触底锁存 `exhausted`，直到不缺电才解除。

两级越限的常量全部在 `backend/energy/balance.py`，数值以该文件为准：

| 常量 | 值 | 含义 |
| --- | --- | --- |
| `LEVEL1_SHORTFALL_RATIO` | 0.05 | 一级：缺口 / 需求 ≥ 5% |
| `LEVEL2_SHORTFALL_RATIO` | 0.15 | 二级：缺口 / 需求 ≥ 15% |
| `LEVEL2_SOC_FLOOR` | 0.15 | 储能低于 15% 且存在缺口时升到二级，无缺口时记一级 |
| `LEVEL1_DWELL_SECONDS` | 3.0 | 一级越限需持续 3 秒 |
| `LEVEL2_DWELL_SECONDS` | 1.0 | 二级越限需持续 1 秒 |
| `POOL_SUPPORT_MW`（`grid.py`） | 0.60 | 上级电网可支撑的净功率，超出部分计弃电或未满足负荷 |
| `FREQ_LEVEL1_HZ`（`frequency.py`） | 49.80 | 频率一级：≤ 49.80 Hz |
| `FREQ_LEVEL2_HZ`（`frequency.py`） | 49.50 | 频率二级：≤ 49.50 Hz |
| `ROCOF_LEVEL1_HZ_S`（`frequency.py`） | 0.80 | 频率变化率一级：|RoCoF| ≥ 0.80 Hz/s |
| `ROCOF_LEVEL2_HZ_S`（`frequency.py`） | 1.50 | 频率变化率二级：|RoCoF| ≥ 1.50 Hz/s |
| `SYSTEM_BASE_MVA`（`frequency.py`） | 60.0 | 频率环的系统基准容量，含上级电网等值 |

四项指标：缺额率为 `shortfall_mw / demand_mw`；负载率为线路 `loading`；SOC 为储能荷电；备用率取 `dispatch_metrics` 的 `reserve_ratio`，当前实现即储能 SOC。判定阈值以上表为准；前端只渲染接口返回值，页面上 0.4 / 0.8 的色调分级仅用于线条与指标块配色，不参与任何判定。

### 演示时钟与归属

- 采样间隔 0.5 秒，由 `backend/digital_twin.py` 的 `SAMPLE_INTERVAL_SECONDS` 定义，`backend/demo.py` 的 `TICK_SECONDS` 与之一致；能源侧在 `backend/energy/runtime.py` 独立定义 `TICK_SECONDS = 0.5`。
- `backend/main.py` 的 `lifespan` 里同时启动 `update_demo` 与 `energy_loop` 两个循环，各自按 0.5 秒推进，不保证严格先后；能源侧每拍读取装置当前毛电功率，最坏情况落后装置一拍。
- `/energy` 的曲线由页面自己维护 180 个采样槽（`HISTORY_SECONDS * 2` = 90 秒），左侧为 90 秒前、右侧为当前；同一块画布画两条序列：总缺口（左轴，实线）与全网储能放电（右轴，虚线），顶部摘要给出 90 秒内的峰值与越限次数，后端不保存该曲线。纵轴按功率自动选档（0.4 MW 起，涨档立即切换、回落跌到当前量程 45% 以下才缩档）；预设上限 4 MW，一旦峰值超出就临时扩到 8 MW，并在图内与卡片说明里写“已超出预设上限，临时扩展至 8 MW”。切换时图内弹提示并同步改写卡片右上角说明。
- 同一张卡片下方还有两条带图：一条“全网最低 SOC / 回充过程”（0–100%），一条“系统频率”（固定 47.5–50.5 Hz，标出 50.0 额定线、49.5 二级线）。频率纵轴**不**自动缩放：频率的量级是固定的，自动缩放会让 0.3 Hz 的跌落看起来和 3 Hz 一样严重。
- `/energy` 顶部“储能 · 30 分钟 / 2 小时”按钮直接调 `POST /api/network/storage-profile` 切档，切换只改容量不改 SOC，切换记录会写进“最近事件”。
- `/energy` 底部“三段式处置方案”每 2 秒取一次 `GET /api/plan`，把当前运行态整理成事前预判、事中响应、事后复盘三栏，每条都带 `severity` 与 `evidence`（悬停可见来源字段），并明确写“只出方案不自动执行”。
- `/energy` 的站级表共九列（电站、净出力、受入、城市负荷、缺口、储能、SOC、事件、建议），可点表头按缺口排序、勾选“只看告警站”；“建议”列渲染后端 `actions`（第一个动作 + 剩余条数，悬停看完整说明），把“切负荷 30% / 储能满放 / 升级通知”从白算变成可见。点任一行会跳到 `/network?focus=<station-id>`，拓扑页只把该站与相连线路描成青色高亮，不改任何数据。页面的“导出记录”按钮把当前 90 秒采样（缺口、放电、最低 SOC）与最近 8 条事件日志存成 JSON，纯前端产物，不是后端归档。
- 并网折算使用 `backend/energy/sites.py` 中 `STATIONS` 的分站效率 `net_fraction`（0.87–0.96），不复用 `backend/demo.py` 的 `STATION_NET_FRACTION = 0.9`；后者只服务首页演示的需求预设（`PRESET_DEMAND_FRACTION = 0.95`）。若后续要回到单一常量，只需改 `sites.py` 的取值，不影响 `demo.py`。
- 装置侧的**能量输入接口**（装置自己吃掉的那部分电，即回环功率/厂用电）已经接上：`sites.RECIRC_AT_FLAT_TOP` 给每台装置一个平顶工况比例（托卡马克 6.0%、仿星器 5.0%、FRC 7.0%），再由 `PHASE_RECIRC_FACTOR` 按运行阶段缩放（平顶 1.0、爬升 1.7、下降 1.4、冷却 0.5、待机 0.35、结束 0），于是“毛电 − 厂用 − 输配损耗 = 上网”。为了不动团队既定的分站并网系数，`station_grid_factor = net_fraction /(1 − 平顶比例)`，平顶工况下净出力与旧口径逐位一致；也因为这个约束，回环比例只能取 5–7%（真实装置通常在 10–25%），这是**刻意让位**给原有口径的结果，不是物理取值。响应里 `stations[].aux_mw`、`stations[].gross_mw`、`stations[].phase`、`balance.totals.aux_mw`、`devices[].phase` 都是新字段；`/energy` 的净出力单元格下方显示“厂用 x.xx”，悬停可看到毛电 = 厂用 + 输配 + 上网的对账式说明。

### 与其他模块的接口联动

- **能源事件 → AI Mission**：能源侧注入扰动成功、或某站站级告警等级变化时，会记入能源侧事件日志（`runtime._event_log`，`GET /api/energy/events` 可读）；若此刻全系统演示（`/api/demo`）正在运行，同一条消息还会以 `actor="能源子 Agent"` 写入 `demo.run.events`，`/mission` 的“装置事件 / 决策回放”会按装置筛选后显示，并带上当时的遥测快照。没有活跃演示时只进能源侧日志，不打扰 Mission。
- **能源“装置跳机” → 装置状态**：`POST /api/inject` 的 `device_trip` 会在数字孪生 `DeviceState` 上打一个带到期时间的 `external_fault` 标记。故障期间 `digital_twin.snapshot()` 的 `gross_electric_mwe` 被压到 0、`telemetry_device()` 的 `phase` 为 `protected`、`demo.fault` 为真，于是 `/mission` 的磁体/安全子 Agent 显示故障信号、直流侧读数为 0，`/digital-twin` 也看到保护态；到期后 snapshot 自动清除标记，与能源侧事件过期同一时刻恢复。这是能源侧与装置侧在“输入/输出接口”之外的第三个共享状态点。
- **全系统演示会话**：`/api/network` 的 `balance.demo` 暴露当前 `run_id / active / elapsed_seconds`，`/energy` 顶部有“系统演示 · 运行中 / 未启动”的胶囊（点击去首页）。`/api/demo/{run_id}/stop` 会调用 `energy.runtime.clear_events()` 并清除所有 `external_fault`，避免演示停止后能源侧注入还在跑。
- **首页净出力同口径**：`backend/demo.py` 的 `grid.generation_mw` 优先取能源侧六站并网净出力合计（`grid.net_basis="energy"`），取不到时才退回旧的“毛电 × 0.90”估算（`net_basis="estimate"`）；预设需求同样按该净出力 × 0.95 计算。首页说明文案随 `net_basis` 切换为“净出力与能源中枢同口径”。
- **站数切换**：`/energy` 顶部“显示站数”可在 5–6 之间切换，前端按 `/api/network?stations=N` 返回的站点集合渲染表格与指标（频率仍为全网频率），用于对比“少建一座站”对潮流与缺口的影响。
- **演示归零**：`/energy` 顶部“演示归零”按钮调用 `POST /api/energy/reset-demo`（`agent.reset_demo()`），清空运行态事件、自动切负荷、待批准需求、异常上报与外部故障标记，停止全部装置脉冲状态机（`phase=idle`，返回 `pulses_stopped`）并清外部故障，四台装置参数回设计基线，SOC 回 0.9 并重新计时，适合答辩时多轮反复演示；`health.pulses_active` 可查看当前是否有脉冲在跑，`health.baseline_source` 恒为 `design_defaults`。
- **储能回充口径**：缺口消失后按额定放电功率的一半（`CHARGE_POWER_FRACTION = 0.5`）、回充效率 0.93 回充，每拍增量 = `功率 × 0.5 × 0.93 × (0.5 / 3600) / 容量`（容量取当前档位，默认 `demo30`）。SOC 从初值 0.9 回满到 1.0 约需 390 秒（6.5 分钟）；2 分钟演示期 SOC 通常停在 91%–96% 的爬升段，不会出现“稳定在 100% 附近”。具体值读 `health.soc_charge_eta_seconds`。
- **分层 Agent 与两类测试事件**（`/energy` 顶部“分层 Agent · 站控台”面板）：统筹 Agent 下方分列托卡马克/仿星器/场反位形/储能/频率与网架子 Agent；站控台按站切换，展示 `/api/network` 的净出力、负荷、SOC、自动切负荷等，并可直接修改该站聚变装置的 `te/ti/ne`。类型①需求经 `POST /api/energy/request` 生成 A/B/C 三方案（均限制在相对基线 +50% 的安全包络内），批准后经 `PATCH /api/digital-twin/devices/{id}/inputs` 真正调参；类型②异常用自由 JSON 提交到 `POST /api/energy/signal`（`device.inputs` / `device.fault`（instability、wall_damage、disruption）/ `load` / `line` / `storage` / `fuel_interrupt` 可任选），相对设计基线偏离 ≥20% 主动汇报并给出可批准方案（`POST /api/energy/advisory/{id}/approve` 或 `/dismiss`），≥50% 或超过硬上限时先斩后奏：装置 `te/ti/ne` 全回设计基线，或对该站自动切负荷 30%（随异常结束自动恢复负荷），并在快照中以 `shed_ratio` 体现；`device.fault` 的同步返回 `autonomous` 只有 1 条“装置保护性停机隔离”；站级切负荷由运行循环每拍监测 `level` 触发（tick 级写 findings/事件日志，不塞进同步 autonomous），级联把纯受电站拖入二级也会自动切负荷 30%，恢复时间取最早到期扰动（注入事件或外部故障）剩余时间 +0.5 s。单靠 `load_surge` 的缺口会优先被储能/上级电网吸收，不一定能打出站级二级，稳定演示二级请用装置故障或三事件叠加。
- **未挂接装置**：数字孪生允许 `POST /api/digital-twin/devices` 注册新装置，但 `sites.STATIONS` 只映射固定的四台；新装置若未挂接站点，会出现在 `/api/network` 的 `unassigned_devices` 与 `/energy` 表头注记里，不再被静默丢弃（暂不自动分配站点）。

### 已知限制

- 频率与惯量是**单区域摆动方程**，不是完整的多机系统：一次调频为 5% 调差的一阶惯性，储能快速频率响应 2% 调差、0.1 s 时间常数，二次调频为频率偏差积分（上限约 0.6 MW）；不建模机组间振荡、保护配合与低频减载的实际动作。惯量只取在线机组 + 上级电网等值，上级按**异步互联**处理，不提供惯量。
- 潮流是迭代直流近似：只算有功、不计网损与电压，支路电抗为相对值；线路容量只用于标记过载，不反过来触发切负荷。迭代次数与残差都返回给前端，收敛性可当场核对。
- 六座电站全部是合成数据，无真实站址与实测负荷；`grid.GEO` 为归一化示意坐标，`/network` 前端另用经纬度表落到真实边界。
- 储能是演示级铭牌：功率 = 负荷 30%，容量按档位折算（默认 30 分钟，可切 2 小时）；回充按额定功率的一半、0.93 效率计算，不建模循环寿命、爬坡与温升。
- 注入控制：同站同类事件直接替换，同站不同类事件（如负荷突增 + 线路降额）可并存并叠加；全网活跃事件最多 3 个（超出 409）；`load_surge` 与 `line_limit` 的幅值取同类事件最大值，不做累乘，避免连点把负荷叠成 2.25 倍。站控台会在该站行提示“该站当前叠加 N 个事件”。
- 能源侧读取装置出力走数字孪生的阶段感知快照，因此装置保护、停机与全系统演示故障会真实反映为净出力归零；未启动演示时托卡马克净出力为 0，属预期行为。
- 装置侧动作只出建议：`level ≥ 1` 时 `actions` 记录建议与是否需确认，不调用 `PATCH /inputs`；前端只展示建议，不自动执行。
- `/api/plan` 是**只读**的三段式方案，刻意没有 `/api/plan/apply`：切负荷与停机仍需人工确认，接口本身不提供执行入口（类型①的调参走 `/api/energy/request` 人工批准路径；类型②的先斩后奏只自动执行“回退至安全限值 / 本站切负荷 30%”两种预设动作）。
- 能源侧 Agent 的阈值与方案系数为演示级固定值（参数偏离基线 20%/负荷 1.2/降额 20% 为一级；偏离 50% 或硬上限 te>40、ti>40、ne>25、负荷 1.5/降额 50% 为二级）；自动切负荷 30% 随异常时长到期后自动恢复；装置物理仿真细化后应改由各堆型自身上报监视指标。

## 当前目录

```text
backend/main.py      服务入口、页面路由和统一 404
backend/digital_twin.py  装置目录与输入输出接口
backend/plasma.py       共用的聚变功率与热储能计算
backend/tokamak_pulse.py 托卡马克脉冲、实际工况与发电量积分
backend/demo.py          全系统演示、功率概览和装置事件
backend/device_agents.py 装置 Agent 与数字孪生采样映射
backend/energy/sites.py  电站配置、并网折算与站级快照
backend/energy/balance.py 供需平衡、储能放电与两级越限判定
backend/energy/grid.py   网架、迭代直流潮流、弃电与缺电
backend/energy/frequency.py 单区域摆动方程、惯量、一次调频与储能 FFR
backend/energy/plan.py    三段式处置方案（只读）
backend/energy/events.py 扰动类型与对电站的倍率影响
backend/energy/runtime.py 电站运行态、平衡循环、储能档位与快照
backend/energy/agent.py   能源侧 Agent（分层状态、需求三方案、异常侦测与先斩后奏）
backend/energy/routes.py 能源侧接口与页面路由
scripts/demo_selfcheck.py 量化自检：告警时延、储能顶、频率跌落、恢复
scripts/energy_balance_probe.py 打印 health 同源实测数字（当前工况 + 参考工况弃电/最高负载/SOC 回满时间）
docs/architecture.svg   分层架构图（装置→站→网架→判定→动作→呈现）
web/index.html       首页与功能导航
web/mission.html     AI Mission 页面
web/static/mission/ AI Mission 样式、交互和模拟引擎
web/digital-twin.html   装置目录与详情
web/static/tokamak/    MAST 平衡数据、托卡马克视图及共用交互
web/static/stellarator/ W7-X 平衡数据及仿星器视图
web/static/frc/         Solov’ev 解析平衡数据及场反位形视图
web/energy.html      能源中枢页面
web/static/energy/   能源中枢样式、轮询与缺口曲线
web/network.html     电网拓扑页面
web/static/network/  电网拓扑投影、贴片布局与视图切换
web/static/geo/china.js 离线省级边界（阿里云 DataV 数据简化）
web/static/tech.css  两个能源页共用的深色控制台皮肤
web/404.html         未开放页面
web/static/base.css  首页和 404 的基础样式
```

## 后续接入

- **AI Mission**（`/mission`）聚焦装置层 Agent；能源中枢 `/energy` 已内置能源侧分层 Agent（统筹 + 装置/储能/网架子 Agent），并通过事件日志与 Mission 演示互相镜像，但两边 Agent 决策逻辑尚未统一。
- **能源模块**（`/network`、`/energy`）已完成：电站、储能（30 分钟 / 2 小时双档位）、城市负荷、迭代直流潮流、频率与惯量、扰动注入、三段式方案，以及站控台、两类 Agent 测试事件（`/api/energy/request`、`/api/energy/signal`）均已接入。
- **任务与治理**（`/governance`）仍未接入，归属待定（需项目负责人指派）。该页以后端网络、电站与子系统 Agent 为输入，记录安全校验与人工决定；能源侧可提供 `/api/network`、`/api/inject` 与 `/api/plan` 作为输入。
- **装置仿真**（`/digital-twin`）由项目负责人后续在后端接入简化物理模型，向电站状态评估和推演提供装置状态与可用出力限制。
