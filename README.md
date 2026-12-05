# Fusion Automation System

面向未来聚变电站与城市能源网络的协同运行演示。首版提供可独立启动的网页首页、功能导航和统一的 404 页面。

## 本地启动

安装 Python 3.12 或更新版本，在仓库根目录执行以下 PowerShell 命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.main:app
```

浏览器打开 [首页](http://127.0.0.1:8000/)。[健康检查](http://127.0.0.1:8000/health) 返回服务状态。依赖安装后，服务可离线运行。

首页的五个功能入口目前返回 HTTP 404。

## 当前目录

```text
backend/main.py   服务入口、首页和统一 404
web/index.html    首页与功能导航
web/404.html      未开放页面的返回入口
web/static/       基础样式
```

## 后续接入

- **AI Mission**（`/mission`）接入任务发起、Agent 状态、方案展示与回放。现有本地原型可在公共接口确定后接入。
- **能源模块**（`/network`、`/energy`）接入电站、储能和城市负荷状态，以及能源调度结果。
- **任务与治理**（`/governance`）在后端串起网络、电站与子系统 Agent，记录安全校验和人工决定。
- **装置仿真**（`/digital-twin`）由项目负责人后续在后端接入简化物理模型，向电站状态评估和推演提供装置状态与可用出力限制。
