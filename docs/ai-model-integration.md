# FAS 真正 AI 模型接入方案

本文说明如何把当前 Mock Agent 替换为可切换的 OpenAI 或 DeepSeek 模型，同时保留现有数字孪生、AI Mission 和单城市供电接口。

## 目标边界

模型负责观察、判断、解释和提出动作。数字孪生负责产生遥测，确定性控制程序负责校验参数、执行保护降功率和更新城市供电。模型不能直接修改装置状态，也不能绕过现有演示事件接口。

一次事件使用同一个 `event_id` 贯穿三个模块。

```text
数字孪生遥测
    ↓
装置 Agent 编排器
    ├─ 等离子体 Agent
    ├─ 磁体子 Agent
    ├─ 热子 Agent
    ├─ 电力子 Agent
    └─ 安全子 Agent
    ↓
结构化事件与建议
    ↓
确定性校验器 → /api/demo/{run_id}/tearing-mode
    ↓
AI Mission 回放 + /api/demo/supply 城市供电
```

## 配置

开发环境使用 `.env` 或操作系统环境变量。密钥只放在后端，不放入仓库，也不让浏览器直接调用模型服务。

```text
FAS_AI_MODE=mock
FAS_AI_PROVIDER=openai
FAS_AI_MODEL=
FAS_AI_API_KEY=
FAS_AI_BASE_URL=
FAS_AI_TIMEOUT_SECONDS=20
FAS_AI_MAX_OUTPUT_TOKENS=1200
```

`FAS_AI_MODE` 取 `mock` 或 `live`。默认使用 `mock`，没有密钥或模型服务不可用时仍可完成演示。

### OpenAI

```text
FAS_AI_MODE=live
FAS_AI_PROVIDER=openai
FAS_AI_MODEL=<部署时选定的 OpenAI 模型>
FAS_AI_API_KEY=<OpenAI API key>
FAS_AI_BASE_URL=https://api.openai.com/v1
```

OpenAI provider 使用官方 Python SDK 的 Responses API。系统提示词、遥测快照和工具定义放在后端。

```python
from openai import OpenAI

client = OpenAI(api_key=os.environ["FAS_AI_API_KEY"])
response = client.responses.create(
    model=os.environ["FAS_AI_MODEL"],
    instructions=system_prompt,
    input=messages,
    tools=tool_definitions,
)
```

### DeepSeek

DeepSeek 提供 OpenAI-compatible API。适配器可以复用 OpenAI SDK 的 client，但请求使用 DeepSeek 的 chat completions 接口。

```text
FAS_AI_MODE=live
FAS_AI_PROVIDER=deepseek
FAS_AI_MODEL=deepseek-flash
FAS_AI_API_KEY=<DeepSeek API key>
FAS_AI_BASE_URL=https://api.deepseek.com
```

```python
from openai import OpenAI

client = OpenAI(
    api_key=os.environ["FAS_AI_API_KEY"],
    base_url=os.environ["FAS_AI_BASE_URL"],
)
response = client.chat.completions.create(
    model=os.environ["FAS_AI_MODEL"],
    messages=messages,
    tools=tool_definitions,
    extra_body={"thinking": {"type": "disabled"}},
)
```

需要推理型分析时，按账户可用模型切换配置，并在适配器中保留同一内部响应格式。不要把供应商特有字段传给前端。

## 插件层

建议增加后端 AI 插件层，而不是让每个 Agent 直接导入供应商 SDK。

```text
backend/ai/
  config.py       环境变量和模式校验
  schemas.py      观察、事件、动作和模型响应
  providers.py    OpenAI / DeepSeek 适配器
  tools.py        可调用工具白名单
  orchestrator.py 子 Agent 分发和事件聚合
  mock.py         可复现的当前规则
```

`providers.py` 暴露统一接口：

```python
class ModelProvider(Protocol):
    def respond(
        self, *, system: str, input: list[dict], tools: list[dict]
    ) -> ModelResponse:
        ...
```

两个 provider 都返回：

```json
{
  "decision": "observe | warn | protect",
  "confidence": 0.0,
  "event_id": "...",
  "reason": "...",
  "tool_calls": [],
  "handoff": "plasma | magnet | thermal | electrical | safety | human"
}
```

模型输出必须经过 Pydantic 校验。超时、限流、拒答、结构错误或低置信度时，回退到 Mock，并记录 `model_fallback` 事件。

## 工具接口

模型只能调用后端注册的工具，不直接发送任意 HTTP 请求。

| 工具 | 用途 | 对应现有接口 |
| --- | --- | --- |
| `read_device_telemetry` | 读取单台装置快照 | `GET /api/digital-twin/devices/{id}` |
| `read_all_telemetry` | 读取同一时点全部装置 | `GET /api/digital-twin/telemetry` |
| `read_device_agent` | 读取装置 Agent 树和事件 | `GET /api/device-agents/{id}` |
| `read_city_supply` | 读取并网点、城市需求和缺口 | `GET /api/demo/supply` |
| `propose_protection` | 生成保护建议 | 内部提案对象 |
| `trigger_tearing_warning` | 触发轻度撕裂模预警 | `POST /api/demo/{run_id}/tearing-mode?severity=warning` |
| `trigger_tearing_protection` | 触发严重撕裂模保护 | `POST /api/demo/{run_id}/tearing-mode?severity=protection` |
| `record_agent_event` | 写入统一事件记录 | 内部事件记录器 |

`trigger_tearing_protection` 仍由策略层确认。策略层检查装置类型、运行阶段、当前事件和本轮是否已经保护过。

## 子 Agent 分发

每个采样周期创建一个 `Observation`，子 Agent 只接收自己的字段和同一个 `event_id`。

```text
Coordinator Agent
  ├─ Plasma Agent       phase, te, ti, ne, fusion_mw
  ├─ Magnet Agent       tearing signal, field reference, pulse phase
  ├─ Thermal Agent      te, ti, thermal energy, ramp trend
  ├─ Electrical Agent   gross, auxiliary, net, city gap
  └─ Safety Agent       warnings, protection lock, allowed actions
```

推荐顺序如下：

1. Plasma Agent 读取遥测，判断是否存在异常候选。
2. Magnet Agent 和 Thermal Agent 并行分析各自指标。
3. Electrical Agent 计算净出力变化对虚拟并网点的影响。
4. Safety Agent 汇总风险，给出 `observe`、`warn` 或 `protect`。
5. Coordinator Agent 合并结果，写入事件并交给策略层。
6. 策略层执行允许的事件接口，AI Mission 和能源网络看到同一个结果。

子 Agent 之间只传结构化结果：`event_id`、`device_id`、`severity`、`evidence`、`recommendation` 和 `confidence`。

## MCP / 插件配置

如果使用 MCP 或内部工具插件，插件只提供上面的白名单工具，使用 `FAS_BASE_URL` 连接 FAS。插件进程不保存模型密钥，模型 provider 在后端读取密钥。

```json
{
  "fas-fusion": {
    "command": "python",
    "args": ["-m", "backend.ai.mcp_server"],
    "env": {
      "FAS_BASE_URL": "http://127.0.0.1:8000",
      "FAS_AI_MODE": "live"
    }
  }
}
```

开发阶段可以不启用 MCP，直接由 `backend/ai/orchestrator.py` 调用 provider。正式部署时再将同一组工具发布为 MCP server。

## 安全回退

```text
模型建议 → JSON Schema 校验 → 策略阈值校验 → 记录模型输出
         → 允许的工具调用 → 数字孪生更新 → 城市供电快照
```

模型不可用时系统回到 Mock。AI Mission 事件中显示“模型不可用，已使用确定性回退”。模型没有权限直接修改温度、密度、脉冲或保护锁。

## 实施顺序

1. 抽取 `schemas.py` 和 `mock.py`，把当前撕裂模预警、保护和回放转换为统一结构。
2. 实现 OpenAI 和 DeepSeek provider，加入超时、重试、Schema 校验和回退。
3. 加入 Coordinator 和四个装置子 Agent，先只读。
4. 开放预警工具，保留人工确认。
5. 开放保护工具的策略层调用，加入审计日志和人工接管。
6. 在 AI Mission 增加 Mock / OpenAI / DeepSeek 模式状态。

验收标准是：同一个 `event_id` 可以在数字孪生、AI Mission 和城市供电图中追踪，OpenAI 与 DeepSeek 可以通过配置切换，模型不可用时 Mock 演示仍然完成。

## 实现状态（2026-12-21）

本仓库已按上述方案接入真实 DeepSeek，作为 FAS 的系统管理 Agent。根据当前项目范围，**只接入 DeepSeek，OpenAI/ChatGPT 适配暂不实现**；上文的 OpenAI 示例保留为后续扩展参考。

已落地：

- `backend/ai/`：`config.py`、`schemas.py`、`providers.py`、`tools.py`、`policy.py`、`mock.py`、`orchestrator.py`、`audit.py`、`routes.py`、`runtime.py`。
- `FAS_AI_MODE=mock|live`；`live` 且使用 DeepSeek 时，配置 `FAS_AI_PROVIDER=deepseek`、`FAS_AI_MODEL=deepseek-flash`、`FAS_AI_API_KEY`；缺少密钥或调用失败时自动回退 Mock，并记录 `model_fallback` 事件。
- 子 Agent 分发：Plasma → Magnet/Thermal/Electrical（并行）→ Safety → Coordinator；所有角色共享同一 `event_id`，只接收各自字段。
- 工具白名单：`read_device_telemetry`、`read_all_telemetry`、`read_device_agent`、`read_city_supply`、`propose_protection`、`trigger_tearing_warning`、`trigger_tearing_protection`、`record_agent_event`。触发类工具只登记提案。
- 确定性策略层：`policy.py` 在数字孪生锁内复核装置类型、平顶阶段、当前事件、本轮保护、置信度、自动场景阈值和人工接管；只有通过后才调用既有撕裂模事件接口。
- 自动场景：`FAS_AI_AUTO=true` 时由后台 Supervisor 调用真实 Agent；`FAS_AI_POLICY_GUARD=true` 会把自动场景动作限制在 0.35 / 0.70 阈值内，模型不可用时立即回到 Mock 阈值完成演示。
- AI Mission 与首页：显示 Mock / DeepSeek 模式、模型、回退原因、最近分析、子 Agent 证据、工具调用、策略结果和审计；支持“运行 Agent 分析”和“人工接管”。
- 接口：`GET /api/ai/status`、`POST /api/ai/analyze`、`GET /api/ai/runs`、`POST /api/ai/takeover`。
- 网页内模式切换：`POST /api/ai/mode` 可在当前服务进程内切换 Mock / live（需已配置 key）；重启服务后回到 `.env` 的默认模式。AI Mission 控制台提供“启动真实 AI 模式 / 切回 Mock 模式”按钮。
- 审计：`.fas-ai-audit.jsonl`（已忽略），只记录分析结果与策略结论，不记录 API key。

说明：自动场景的阈值安全网会在模型决策低于阈值要求时回退到 Mock 并完成预警/保护；手动场景则由模型依据遥测与子 Agent 证据决策，策略层仍执行装置类型、平顶、事件与置信度校验。`FAS_AI_POLICY_GUARD=false` 可关闭自动场景阈值安全网（不建议在演示中关闭）。
