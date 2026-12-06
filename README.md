# Fusion Automation System

面向未来聚变电站与城市能源网络的协同运行演示。首页展示多电站控制台，AI Mission V2 提供人类需求、主动异常报告和分层 Agent 交互。

## 本地启动

安装 Python 3.12 或更新版本，在仓库根目录执行以下 PowerShell 命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.main:app
```

浏览器打开 [首页](http://127.0.0.1:8000/)。[健康检查](http://127.0.0.1:8000/health) 返回服务状态。依赖安装后，服务可离线运行。

首页默认展示 6 座演示电站，可切换 5–10 座（另保留 3 座）。打开 [AI Mission](http://127.0.0.1:8000/mission)，提交目标 MW 和时长，比较候选与推荐方案，通过演示预算检查后批准并模拟执行。执行前后出力与储能消耗可对照查看。

异常测试独立于任务输入：一级异常主动报告并等待审批；二级装置异常先按演示规则隔离，再汇报。知悉报告不会恢复隔离站，供能不足仍显示缺口。首页、任务、异常和回放在同一文档中切换并保留状态，支持浏览器前进后退。刷新页面或离开到其他模块会清空内存记录，请先导出 JSON。

[全部模块](http://127.0.0.1:8000/modules) 保留团队原有五个入口；`/network`、`/digital-twin`、`/energy`、`/governance` 仍返回统一 HTTP 404。

## 当前目录

```text
backend/main.py      服务入口、页面路由和统一 404
web/index.html       团队功能导航（/modules）
web/mission.html     共用前端（/ 首页控制台、/mission 任务页）
web/static/mission/ AI Mission 样式、交互和模拟引擎
web/404.html         未开放页面
web/static/base.css  首页和 404 的基础样式
tests/              引擎与页面路由回归测试
docs/mission/       接入说明、演示步骤与数据适配约定
```

## 后续接入

- **AI Mission**（`/mission`）已接入 V2 前端。当前 Agent、指标、阈值、容量与紧急动作均为浏览器演示规则，不调用大模型或真实设备；正式公共接口确定后再接入后端权威状态。
- **能源模块**（`/network`、`/energy`）接入电站、储能和城市负荷状态，以及能源调度结果。
- **任务与治理**（`/governance`）在后端串起网络、电站与子系统 Agent，记录安全校验和人工决定。
- **装置仿真**（`/digital-twin`）由项目负责人后续在后端接入简化物理模型，向电站状态评估和推演提供装置状态与可用出力限制。

## 测试

Node.js 18+ 可直接运行前端引擎测试，无需 npm 安装：

```powershell
node --test tests/mission-engine.test.cjs
```

Python 页面路由测试需要开发依赖：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
```

接入范围与演示检查见 [V2 集成说明](docs/mission/集成说明.md)。
