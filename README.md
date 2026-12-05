# Fusion Automation System

面向未来聚变电站与城市能源网络的协同运行演示。目前提供可独立启动的网页首页和 AI Mission 任务控制台。

## 本地启动

安装 Python 3.12 或更新版本，在仓库根目录执行以下 PowerShell 命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.main:app
```

浏览器打开 [首页](http://127.0.0.1:8000/)。[健康检查](http://127.0.0.1:8000/health) 返回服务状态。依赖安装后，服务可离线运行。

打开 [AI Mission](http://127.0.0.1:8000/mission)，选择预设场景并启动 Agent 协作。完成分析后可比较方案、运行模拟检查、提交人工决定和回放过程。模拟逻辑在浏览器内运行，刷新会清空当前任务，可提前导出记录。首页的其余四个功能入口目前返回 HTTP 404。

## 当前目录

```text
backend/main.py      服务入口、页面路由和统一 404
web/index.html       首页与功能导航
web/mission.html     AI Mission 页面
web/static/mission/ AI Mission 样式、交互和模拟引擎
web/404.html         未开放页面
web/static/base.css  首页和 404 的基础样式
```

## 后续接入

- **AI Mission**（`/mission`）已接入组员的前端原型。公共接口确定后，页面将从后端读取任务状态、候选方案、校验结果和回放事件。
- **能源模块**（`/network`、`/energy`）接入电站、储能和城市负荷状态，以及能源调度结果。
- **任务与治理**（`/governance`）在后端串起网络、电站与子系统 Agent，记录安全校验和人工决定。
- **装置仿真**（`/digital-twin`）由项目负责人后续在后端接入简化物理模型，向电站状态评估和推演提供装置状态与可用出力限制。
