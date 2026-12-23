import { connectDemo } from "../demo-client.js";
import { phases } from "../device-phases.js";
import { aiProviderLabel, demoDeviceUrl, postOperation } from "../operations.js";
import { mountReviews } from "./reviews.js";
import { mountFrcTimeline } from "./frc-timeline.js";

const element = id => typeof document === "undefined" ? null : document.getElementById(id);
const api = "/api/device-agents";
const selector = element("monitored-device");
const fault = element("live-fault");
const severity = element("fault-severity");
const eventSources = { operator: "操作员触发", agent: "Agent 自动检测" };
const titles = {
  magnet: "磁体子 Agent", thermal: "热子 Agent", electrical: "电力子 Agent", safety: "安全子 Agent",
};
const symbols = { magnet: "磁", thermal: "热", electrical: "电", safety: "安" };
const viewNames = { live: "实时协作", replay: "决策回放", guide: "演示说明" };
const statusLabels = {
  reference: "平衡参考值", fault_signal: "收到异常信号", tracking: "读取模型数据",
  monitoring: "监控中", warning: "预警观察", protecting: "保护已触发",
};
const metricSpecs = {
  fuel: ["实际燃料", value => ({ dt: "D–T", dhe3: "D–³He" })[value]],
  electron_density_1e19_m3: ["中心电子密度", "× 10¹⁹ m⁻³"],
  fusion_mw: ["聚变功率", "MW"],
  neutron_mw: ["中子功率", "MW"],
  axis_toroidal_field_t: ["磁轴环向磁场", "T"],
  axis_toroidal_field_min_t: ["磁轴环向磁场（最小）", "T"],
  axis_toroidal_field_max_t: ["磁轴环向磁场（最大）", "T"],
  axial_field_scale_t: ["轴向磁场尺度", "T"],
  plasma_current_ma: ["等离子体电流", "MA"],
  field_periods: ["场周期数", ""],
  tearing_mode_injected: ["撕裂模演示信号", value => value ? "已发现" : "未发现"],
  mock_tearing_signal: ["Mock 撕裂模信号（0–1）", ""],
  electron_temperature_kev: ["中心电子温度 Tₑ", "keV"],
  ion_temperature_kev: ["中心离子温度 Tᵢ", "keV"],
  plasma_thermal_energy_mj: ["等离子体热储能", "MJ"],
  gross_electric_mwe: ["装置毛电功率", "MWe"],
  net_electric_mwe: ["装置净电功率", "MWe"],
  electric_efficiency: ["热电转换假设", value => `${(100 * value).toFixed(0)}%`],
  pulse_gross_energy_mwh: ["脉冲累计毛电量", value => `${formatNumber(1000 * value)} kWh`],
  restart_locked: ["保护锁定", value => value ? "已锁定" : "未锁定"],
  fault: ["保护事件", value => value === "tearing_mode" ? "撕裂模（演示）" : "—"],
  phase: ["当时运行阶段", value => phases[value]],
  revision: ["工况版本", ""],
};
const formatNumber = value => value !== 0 && Math.abs(value) < 0.001 ? value.toExponential(2) :
  value.toLocaleString("zh-CN", { maximumFractionDigits: 3 });

// --- System management Agent (DeepSeek) integration -----------------------
// The console talks to the frozen /api/ai contract independently from the
// device snapshot stream.  Pure helpers live in this module (and are exported)
// so the mode, event fallback and request-body rules can be unit tested without
// a browser; the DOM wiring is initialised only when a document exists.
const aiStatusUrl = "/api/ai/status";
const aiAnalyzeUrl = "/api/ai/analyze";
const aiTakeoverUrl = "/api/ai/takeover";
const aiModeUrl = "/api/ai/mode";
const aiRunsUrl = "/api/ai/runs?limit=5";
const aiStatusPollMs = 2000;
const aiRunsRefreshMs = 8000;
const aiHistoryLimit = 5;

const decisionLabels = { observe: "观察", warn: "预警", protect: "保护" };
const roleLabels = { plasma: "等离子体", magnet: "磁体", thermal: "热", electrical: "电力", safety: "安全" };
const handoffLabels = { ...roleLabels, human: "人工" };
const sourceLabels = { model: "真实模型", mock: "Mock 规则", fallback: "确定性回退" };
const policyStatusLabels = { applied: "已执行", skipped: "已跳过", denied: "已拒绝", proposed: "已提议" };
const policyActionLabels = {
  trigger_tearing_warning: "触发撕裂模预警",
  trigger_tearing_protection: "触发撕裂模保护",
  propose_protection: "提议保护",
  record_agent_event: "记录 Agent 事件",
  none: "无处置",
};
const toolLabels = {
  read_device_telemetry: "读取装置遥测",
  read_all_telemetry: "读取全部遥测",
  read_device_agent: "读取装置 Agent",
  read_city_supply: "读取城市供电",
  propose_protection: "提议保护",
  trigger_tearing_warning: "触发撕裂模预警",
  trigger_tearing_protection: "触发撕裂模保护",
  record_agent_event: "记录 Agent 事件",
};
const riskLabels = { normal: "正常", watch: "关注", warning: "预警", protection: "保护", unknown: "未知" };
const policyTones = { applied: "ok", skipped: "skipped", denied: "error", proposed: "proposed" };

const asText = value => typeof value === "string" ? value.trim() : "";

export function normalizeDecision(value) {
  if (typeof value !== "string") return "";
  const key = value.trim().toLowerCase();
  if (key === "warning") return "warn";
  if (key === "protection") return "protect";
  if (key === "safe") return "observe";
  return key;
}

export function decisionLabel(value) {
  const key = normalizeDecision(value);
  return decisionLabels[key] ?? (key || "未知");
}

export function roleLabel(value) {
  const key = asText(value).toLowerCase();
  return roleLabels[key] ?? (key || "未知");
}

export function handoffLabel(value) {
  const key = asText(value).toLowerCase();
  return handoffLabels[key] ?? (key || "未知");
}

export function sourceLabel(value) {
  const key = asText(value).toLowerCase();
  return sourceLabels[key] ?? (key || "未知");
}

export function providerLabel(value) {
  const key = asText(value);
  if (!key) return "DeepSeek";
  return aiProviderLabel(key);
}

export function policyStatusLabel(value) {
  const key = asText(value).toLowerCase();
  return policyStatusLabels[key] ?? (key || "未知");
}

export function policyActionLabel(value) {
  const key = asText(value).toLowerCase() || "none";
  return policyActionLabels[key] ?? key;
}

export function toolLabel(value) {
  return toolLabels[asText(value)] ?? "";
}

export function toolKind(call) {
  if (!call || typeof call !== "object") return "已执行";
  if (call.proposed) return "提议";
  if (call.ok === false) return "失败";
  return asText(call.name).startsWith("read_") ? "只读" : "已执行";
}

export function confidenceValue(value) {
  const number = typeof value === "string" ? Number(value.trim()) : value;
  return typeof number === "number" && Number.isFinite(number) ? Math.min(1, Math.max(0, number)) : null;
}

export function formatConfidence(value) {
  const number = confidenceValue(value);
  return number === null ? "—" : `${number.toFixed(2)}（${Math.round(number * 100)}%）`;
}

// Mode-label text: live "DeepSeek · deepseek-flash", fallback "Mock 确定性回退",
// mock "Mock 模式".  The fallback reason is shown in the title and status grid.
export function describeAiMode(status) {
  if (!status || typeof status !== "object") {
    return { label: "正在读取 AI 模式…", state: "loading", reason: "", title: "正在读取 AI 状态" };
  }
  const requested = status.requested_mode === "live" ? "live" : "mock";
  const mode = status.mode === "live" ? "live" : "mock";
  const reason = asText(status.reason);
  const fallback = Boolean(status.fallback)
    || (requested === "live" && mode !== "live")
    || (mode === "live" && status.configured === false);
  const provider = providerLabel(status.provider);
  const model = asText(status.model) || "deepseek-flash";
  if (mode === "live" && !fallback && status.live !== false && status.configured !== false) {
    return {
      label: `${provider} · ${model}`,
      state: "live",
      reason,
      title: `真实 Agent 模式：${provider} · ${model}`,
    };
  }
  if (fallback) {
    return {
      label: "Mock 确定性回退",
      state: "fallback",
      reason,
      title: reason || "真实模型不可用，已回退到确定性 Mock 规则",
    };
  }
  return {
    label: "Mock 模式",
    state: "mock",
    reason,
    title: reason || "未启用真实模型，使用确定性 Mock 规则",
  };
}

export function describeAiAvailability(status) {
  if (!status || typeof status !== "object") return { label: "—", state: "unknown" };
  const mode = describeAiMode(status);
  if (mode.state === "live") return { label: "真实模型可用", state: "live" };
  if (mode.state === "fallback") return { label: "不可用，已回退到 Mock", state: "fallback" };
  return { label: "未启用（Mock 模式）", state: "mock" };
}

export function normalizeAiStatus(raw) {
  if (!raw || typeof raw !== "object") return null;
  const requestedRaw = raw.requested_mode === "live" || raw.requested_mode === "mock" ? raw.requested_mode : null;
  const modeRaw = raw.mode === "live" || raw.mode === "mock" ? raw.mode : null;
  if (!modeRaw && !requestedRaw) return null;
  const mode = modeRaw ?? requestedRaw;
  const requested = requestedRaw ?? mode;
  const seconds = Number(raw.auto_interval_seconds);
  const threshold = Number(raw.min_confidence);
  return {
    requested_mode: requested,
    mode,
    public_demo: raw.public_demo === true,
    provider: asText(raw.provider) || "deepseek",
    model: asText(raw.model) || "deepseek-flash",
    configured: typeof raw.configured === "boolean" ? raw.configured : mode === "live",
    live: typeof raw.live === "boolean" ? raw.live : mode === "live",
    fallback: typeof raw.fallback === "boolean" ? raw.fallback : requested === "live" && mode !== "live",
    reason: asText(raw.reason) || null,
    auto_enabled: typeof raw.auto_enabled === "boolean" ? raw.auto_enabled : true,
    auto_interval_seconds: Number.isFinite(seconds) && seconds > 0 ? seconds : 2,
    min_confidence: Number.isFinite(threshold) ? Math.min(1, Math.max(0, threshold)) : 0.6,
    policy_guard: typeof raw.policy_guard === "boolean" ? raw.policy_guard : true,
    takeover: Boolean(raw.takeover),
    active_run_id: typeof raw.active_run_id === "string" && raw.active_run_id ? raw.active_run_id : null,
    auto_managed: Boolean(raw.auto_managed),
    busy: Boolean(raw.busy),
    last_run: raw.last_run && typeof raw.last_run === "object" ? raw.last_run : null,
  };
}

export function runKey(run) {
  if (!run || typeof run !== "object") return "";
  if (run.audit_id) return `audit:${run.audit_id}`;
  return `run:${asText(run.event_id)}|${asText(run.finished_at)}|${normalizeDecision(run.decision)}`;
}

export function shouldAdoptRun(current, candidate) {
  if (!candidate || typeof candidate !== "object") return false;
  if (!current || typeof current !== "object") return true;
  if (runKey(candidate) === runKey(current)) return false;
  const candidateTime = Date.parse(candidate.finished_at || "");
  const currentTime = Date.parse(current.finished_at || "");
  if (Number.isFinite(candidateTime) && Number.isFinite(currentTime) && candidateTime < currentTime) return false;
  return true;
}

export function buildAnalyzeBody({ deviceId, runId, demoActive = true } = {}) {
  const body = { apply: true };
  if (deviceId) body.device_id = deviceId;
  // Bind the analysis to the current run only while the demonstration is
  // active.  After a demo ends the snapshot keeps the old run_id, and the
  // backend rejects stale ids with 409; omitting it keeps read-only analysis
  // available exactly as the console promises.
  if (runId && demoActive) body.run_id = runId;
  return body;
}

export function describeEventAi(event) {
  if (!event || typeof event !== "object") return null;
  const ai = event.ai && typeof event.ai === "object" ? event.ai : null;
  const text = asText(event.event);
  const fallbackReason = ai ? asText(ai.fallback_reason) : "";
  const fallback = Boolean(ai && (ai.fallback || ai.source === "fallback" || fallbackReason))
    || text.includes("回退");
  const rawReason = ai ? asText(ai.reason) : "";
  const reason = rawReason && !text.includes(rawReason) ? rawReason : "";
  const decision = normalizeDecision(ai?.decision) || normalizeDecision(event.severity);
  const confidence = confidenceValue(ai?.confidence);
  const source = ai ? asText(ai.source) : "";
  const provider = ai ? providerLabel(ai.provider) : "";
  const model = ai ? asText(ai.model) : "";
  const meta = [];
  if (confidence !== null) meta.push(`置信度 ${confidence.toFixed(2)}`);
  if (source) meta.push(sourceLabel(source));
  if (provider || model) meta.push([provider, model].filter(Boolean).join(" · "));
  if (!ai && !fallback) return null;
  if (!decision && !meta.length && !fallback && !reason) return null;
  return {
    decision,
    decisionText: decision ? decisionLabel(decision) : "",
    confidence,
    meta: meta.join(" · "),
    reason,
    fallback,
    fallbackText: fallback
      ? `模型不可用，已使用确定性回退：${fallbackReason || "已回退到 Mock 确定性规则"}`
      : "",
  };
}

const query = new URLSearchParams(typeof window === "undefined" ? "" : window.location.search);
let selected = query.get("device");
let view = Object.hasOwn(viewNames, query.get("view")) ? query.get("view") : "live";
let replayEventId = null;
let refreshReviews;
let renderFrcTimeline;
let latest;
let pending = false;
let catalogKey;
let eventKey;
let recordedEvents = [];
let replayIndex = 0;
let replayTimer;
const cards = new Map();
const deviceButtons = new Map();
let aiStatus = null;
let aiStatusFailed = false;
let aiStatusInFlight = null;
let aiStatusTimer;
let aiModeBusy = false;
let aiTakeover = false;
let aiTakeoverBusy = false;
let aiAnalyzing = false;
let aiCurrentRun = null;
let aiRuns = [];
let aiRunsFailed = false;
let aiRunsInFlight = null;
let aiRunsLastAttemptAt = 0;
let aiLastStatusRunKey = "";

function renderParameters(list, parameters) {
  const known = Object.entries(parameters).filter(([key]) => Object.hasOwn(metricSpecs, key));
  list.replaceChildren(...known.map(([key, value]) => {
    const [label, unit] = metricSpecs[key];
    const item = document.createElement("div");
    const name = document.createElement("dt");
    name.textContent = label;
    const reading = document.createElement("dd");
    reading.textContent = value === null ? "—" : typeof unit === "function" ? unit(value) :
      [formatNumber(value), unit].filter(Boolean).join(" ");
    item.append(name, reading);
    return item;
  }));
}

function renderChildren(children) {
  for (const child of children) {
    if (!cards.has(child.role)) {
      const card = document.createElement("article");
      card.className = "panel";
      const header = document.createElement("div");
      header.className = "child-heading";
      const role = document.createElement("h3");
      role.className = "agent-role";
      const symbol = document.createElement("span");
      symbol.className = "agent-symbol";
      symbol.setAttribute("aria-hidden", "true");
      symbol.textContent = symbols[child.role];
      role.append(symbol, document.createTextNode(titles[child.role]));
      const status = document.createElement("small");
      header.append(role, status);
      const parameters = document.createElement("dl");
      parameters.className = "parameters";
      card.append(header, parameters);
      if (child.role === "magnet") {
        const note = document.createElement("p");
        note.className = "child-note";
        note.textContent = "磁场和电流来自静态平衡模型。";
        card.append(note);
      }
      element("child-agents").append(card);
      cards.set(child.role, { status, parameters });
    }
    const card = cards.get(child.role);
    card.status.textContent = statusLabels[child.status];
    card.status.classList.toggle("warning", ["fault_signal", "protecting"].includes(child.status));
    renderParameters(card.parameters, child.parameters);
  }
}

function renderRisks(frame) {
  const risks = frame.risks || [];
  const summary = frame.risk_summary || {};
  const summaryLabel = summary.protection_locked ? "保护锁定中" : riskLabels[summary.state] || "监测中";
  element("mission-risk-summary").textContent = `${summaryLabel} · ${summary.active_count || 0}/${summary.risk_count || risks.length} 项关注`;
  element("mission-risks").replaceChildren(...risks.map(risk => {
    const card = document.createElement("article");
    const state = risk.protection_locked ? "protection" : risk.state;
    card.className = `mission-risk mission-risk--${state}`;
    const heading = document.createElement("strong");
    heading.textContent = risk.label;
    const badge = document.createElement("span");
    badge.textContent = risk.protection_locked ? "保护锁定中" : riskLabels[state] || state;
    const value = document.createElement("p");
    value.textContent = risk.value == null ? "暂无实际信号" :
      `实际 ${Number(risk.value).toFixed(3)} · ${riskLabels[risk.state] || risk.state}`;
    const threshold = document.createElement("small");
    threshold.textContent = `预警 ${risk.threshold.warning} · 保护 ${risk.threshold.protection}`;
    card.append(heading, badge, value, threshold);
    if (risk.injected_signal) {
      const injected = document.createElement("small");
      injected.textContent = `模拟注入 ${risk.injected_signal.value.toFixed(3)} · ${riskLabels[risk.injected_signal.state]}`;
      card.append(document.createElement("br"), injected);
    }
    return card;
  }));
}

function eventSignature(event) {
  const ai = event.ai && typeof event.ai === "object" ? event.ai : null;
  return [
    event.time_seconds, event.actor, event.event, event.event_id || "",
    ai ? [ai.event_id, ai.audit_id, ai.decision, ai.confidence, ai.source, ai.mode, ai.provider, ai.model, ai.fallback, ai.fallback_reason, ai.reason].join("~") : "",
  ].join("|");
}

function renderEventAi(ai) {
  const box = document.createElement("div");
  box.className = "event-ai";
  box.dataset.fallback = ai.fallback ? "true" : "false";
  if (ai.decisionText || ai.meta) {
    const head = document.createElement("div");
    head.className = "event-ai-head";
    if (ai.decisionText) {
      const badge = document.createElement("span");
      badge.className = `ai-badge ai-badge--${ai.decision}`;
      badge.textContent = ai.decisionText;
      badge.title = `Agent 决策：${ai.decisionText}`;
      head.append(badge);
    }
    if (ai.meta) {
      const meta = document.createElement("span");
      meta.className = "event-ai-meta";
      meta.textContent = ai.meta;
      head.append(meta);
    }
    box.append(head);
  }
  if (ai.reason) {
    const reason = document.createElement("p");
    reason.className = "event-ai-reason";
    reason.textContent = `原因：${ai.reason}`;
    box.append(reason);
  }
  if (ai.fallback) {
    const fallback = document.createElement("p");
    fallback.className = "event-ai-fallback";
    fallback.textContent = ai.fallbackText;
    box.append(fallback);
  }
  return box;
}

function renderEventItem(event) {
  const item = document.createElement("li");
  const time = document.createElement("span");
  time.className = "event-time";
  time.textContent = `${event.time_seconds.toFixed(1)} 演示秒`;
  const actor = document.createElement("strong");
  actor.className = "event-actor";
  actor.textContent = event.source ? `${event.actor} · ${eventSources[event.source]}` : event.actor;
  const detail = document.createElement("span");
  detail.className = "event-detail";
  detail.textContent = event.event;
  item.append(time, actor, detail);
  const ai = describeEventAi(event);
  if (ai) item.append(renderEventAi(ai));
  return item;
}

function renderEvents(snapshot, deviceId) {
  const events = snapshot.events.filter(event => replayEventId ? event.event_id === replayEventId :
    event.device_id === deviceId || event.storage);
  const key = `${snapshot.run_id}/${deviceId}/${events.length}/${events.map(eventSignature).join("||")}`;
  if (key === eventKey) return;
  eventKey = key;
  recordedEvents = events;
  element("live-events-empty").hidden = Boolean(recordedEvents.length);
  element("event-count").textContent = `${recordedEvents.length} 条`;
  element("open-replay").disabled = !recordedEvents.length;
  element("export-events").disabled = !recordedEvents.length;
  element("live-events").replaceChildren(...recordedEvents.map(renderEventItem));
  element("replay-list").replaceChildren(...recordedEvents.map((event, index) => {
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "button";
    button.textContent = `${event.time_seconds.toFixed(1)} 秒 · ${event.actor}`;
    button.addEventListener("click", () => seek(index));
    item.append(button);
    return item;
  }));
}

function renderReplay(device) {
  const event = recordedEvents[replayIndex];
  element("replay-device").textContent = device ? `${device.name} · 事件历史快照` : "正在读取装置事件";
  element("replay-empty").hidden = Boolean(event);
  element("replay-body").hidden = !event;
  const chartEventId = event?.event_id;
  renderFrcTimeline?.(chartEventId ? recordedEvents.filter(item => item.event_id === chartEventId) : [], event);
  if (!event) return;
  element("replay-time").textContent = `${event.time_seconds.toFixed(1)} 演示秒`;
  element("replay-title").textContent = event.source ? `${event.actor} · ${eventSources[event.source]}` : event.actor;
  const operation = event.operation;
  const pulse = event.snapshot?.frc_pulse;
  const signal = operation?.signal;
  const grid = operation?.grid;
  element("replay-detail").textContent = [
    event.event, event.event_id && `事件 ${event.event_id}`,
    pulse && `${pulse.elapsed_ms.toFixed(1)} 仿真 ms`,
    signal && `${signal.risk_id} = ${signal.value}（保护阈值 ${signal.threshold.protection}）`,
    grid && `库存补供 ${grid.storage_discharge_mw.toFixed(3)} MW · 剩余缺口 ${grid.shortfall_mw.toFixed(3)} MW`,
  ].filter(Boolean).join(" · ");
  const range = element("replay-range");
  range.max = recordedEvents.length - 1;
  range.value = replayIndex;
  element("replay-position").value = `${replayIndex + 1} / ${recordedEvents.length}`;
  element("replay-prev").disabled = replayIndex === 0;
  element("replay-next").disabled = replayIndex === recordedEvents.length - 1;
  element("replay-play").disabled = recordedEvents.length < 2;
  const frame = event.snapshot;
  renderParameters(element("replay-parameters"), frame ? {
    phase: frame.phase, revision: frame.revision, restart_locked: frame.restart_locked,
    electron_temperature_kev: frame.actual_inputs.te,
    ion_temperature_kev: frame.actual_inputs.ti,
    electron_density_1e19_m3: frame.actual_inputs.ne,
    gross_electric_mwe: frame.gross_electric_mwe,
    net_electric_mwe: frame.net_electric_mwe,
  } : {});
  [...element("replay-list").querySelectorAll("button")].forEach((button, index) => {
    if (index === replayIndex) button.setAttribute("aria-current", "step");
    else button.removeAttribute("aria-current");
  });
}

function currentDevice() {
  return latest?.devices.find(({ device }) => device.id === selected)?.device;
}

function stopReplay() {
  window.clearInterval(replayTimer);
  replayTimer = undefined;
  element("replay-play").textContent = "自动播放";
}

function seek(index) {
  stopReplay();
  replayIndex = index;
  renderReplay(currentDevice());
}

function updateUrl() {
  const url = new URL(window.location.href);
  url.searchParams.set("view", view);
  if (selected) url.searchParams.set("device", selected);
  window.history.replaceState(null, "", url);
}

function showView() {
  for (const name of Object.keys(viewNames)) element(`view-${name}`).hidden = view !== name;
  for (const button of document.querySelectorAll(".nav-item")) {
    if (button.dataset.view === view) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  element("mission-breadcrumb").textContent = viewNames[view];
  if (view === "replay") renderReplay(currentDevice());
}

function selectDevice(id) {
  replayEventId = null;
  if (selected !== id) seek(0);
  selected = id;
  updateUrl();
  render(latest, pending);
}

function render(snapshot, busy) {
  latest = snapshot;
  pending = busy;
  renderAiActionState();
  const key = snapshot.devices.map(({ device }) => device.id).join("/");
  if (key !== catalogKey) {
    selector.replaceChildren(...snapshot.devices.map(({ device }) => new Option(device.name, device.id)));
    const list = element("sidebar-devices");
    deviceButtons.clear();
    list.replaceChildren(...snapshot.devices.map(({ device }) => {
      const item = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "sidebar-device";
      const label = document.createElement("span");
      label.textContent = device.name;
      const status = document.createElement("small");
      button.append(label, status);
      button.addEventListener("click", () => selectDevice(device.id));
      deviceButtons.set(device.id, { button, status });
      item.append(button);
      return item;
    }));
    catalogKey = key;
  }
  const frame = snapshot.devices.find(({ device }) => device.id === selected) ?? snapshot.devices[0];
  element("live-run").hidden = !frame;
  element("live-twin").hidden = !frame;
  selector.disabled = !frame;
  if (!frame) {
    element("live-status").textContent = "装置目录为空。";
    return;
  }
  const { device, phase, plasma } = frame;
  if (selected !== device.id) seek(0);
  selected = device.id;
  selector.value = selected;
  const mode = frame.run_id ? "全系统演示" : phase === "steady" ? "稳态示例工况" : "独立数字孪生";
  const time = new Date(frame.sampled_at).toLocaleTimeString("zh-CN", { hour12: false });
  element("live-status").textContent = `${device.type_label} · ${mode} · 最新采样 ${time}`;
  element("live-twin").href = `/digital-twin/${device.id}`;
  element("plasma-title").textContent = `${device.name} · 等离子体 Agent`;
  const summary = element("plasma-status");
  summary.textContent = `${phases[phase]} · ${statusLabels[plasma.status]}`;
  summary.closest(".plasma").classList.toggle("protecting", plasma.status === "protecting");
  renderParameters(element("plasma-parameters"), plasma.parameters);
  renderRisks(frame);
  renderChildren(plasma.children);
  for (const entry of snapshot.devices) {
    const { button, status } = deviceButtons.get(entry.device.id);
    if (entry.device.id === selected) button.setAttribute("aria-current", "true");
    else button.removeAttribute("aria-current");
    const protection = entry.plasma.status === "protecting";
    const warning = entry.tearing_warning || entry.risk_summary?.state === "warning";
    status.textContent = protection ? "保护/暂停" : warning ? "预警" : phases[entry.phase];
    status.classList.toggle("warning", protection || warning);
  }
  const previousEventKey = eventKey;
  renderEvents(snapshot, selected);
  if (eventKey !== previousEventKey) {
    replayIndex = Math.min(replayIndex, Math.max(0, recordedEvents.length - 1));
    if (view === "replay") renderReplay(device);
  }

  const activeTokamak = snapshot.active && snapshot.scenario !== "device_monitoring" && device.type === "tokamak";
  const manual = activeTokamak && snapshot.scenario === "manual" && !snapshot.protection_used;
  element("fault-controls").hidden = !manual;
  severity.options[0].disabled = frame.tearing_warning;
  if (frame.tearing_warning) severity.value = "protection";
  severity.disabled = busy || !frame.can_inject_tearing_mode;
  fault.disabled = busy || !frame.can_inject_tearing_mode;
  const hint = element("fault-hint");
  hint.hidden = !activeTokamak;
  if (snapshot.scenario === "auto_tearing_mode") {
    hint.textContent = snapshot.decision_fallback ? `本轮已回退至 Mock：${snapshot.decision_fallback}` :
      snapshot.decision_mode === "live" ? "托卡马克 01 进入平顶后，真实模型根据模拟信号和遥测判定。" :
      "托卡马克 01 进入平顶后，Agent 根据模拟信号自动研判。";
  } else if (snapshot.protection_used) {
    hint.textContent = "本轮保护已触发。重新启动演示可再测试一次。";
  } else if (frame.tearing_warning) {
    hint.textContent = "轻度预警期间保持当前工况，可升级为严重异常。";
  } else {
    hint.textContent = "平顶期可触发撕裂模。轻度异常只上报，严重异常触发保护。";
  }
}

// --- System management Agent console --------------------------------------
async function requestAiJson(url, { method = "GET", body } = {}) {
  let response;
  try {
    response = await fetch(url, {
      method,
      cache: "no-store",
      ...(body !== undefined && { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
    });
  } catch {
    throw new Error("无法连接 AI 服务，请确认后端已启动后重试。");
  }
  let payload = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }
  if (!response.ok) {
    const detail = payload && typeof payload.detail === "string" ? payload.detail.trim() : "";
    const fallback = response.status === 409
      ? "Agent 状态已变化或已有分析在运行，请稍后重试。"
      : response.status === 503 ? "AI 服务暂时不可用，请稍后重试。" : "AI 请求失败，请稍后重试。";
    throw new Error(detail || fallback);
  }
  if (!payload || typeof payload !== "object") throw new Error("AI 服务返回了无法识别的数据。");
  return payload;
}

function createNode(tag, className, text) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (text !== undefined && text !== null) item.textContent = String(text);
  return item;
}

function formatSeconds(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return "2";
  return Number.isInteger(number) ? String(number) : number.toFixed(1);
}

function formatClock(iso) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleTimeString("zh-CN", { hour12: false });
}

function formatElapsed(value) {
  const number = Number(value);
  return value !== null && value !== undefined && value !== "" && Number.isFinite(number)
    ? `${Math.max(0, Math.round(number))} ms`
    : "—";
}

function formatArguments(value) {
  try {
    const text = JSON.stringify(value);
    return text === undefined ? String(value) : text;
  } catch {
    return String(value);
  }
}

function evidenceList(value) {
  if (Array.isArray(value)) {
    return value
      .map(item => (item === null || item === undefined ? "" : String(item).trim()))
      .filter(Boolean);
  }
  const text = asText(value);
  return text ? [text] : [];
}

function policyTone(status) {
  return policyTones[status] || "skipped";
}

function appendAiDetail(list, label, value, valueClass = "") {
  const item = createNode("div", "ai-detail");
  item.append(createNode("dt", "", label), createNode("dd", valueClass, value));
  list.append(item);
}

function announceAi(message) {
  const region = element("ai-live-region");
  if (!region) return;
  if (region.textContent === message) {
    region.textContent = "";
    window.setTimeout(() => { region.textContent = message; }, 30);
  } else {
    region.textContent = message;
  }
}

function showAiError(message) {
  const error = element("ai-console-error");
  error.textContent = message || "";
  error.hidden = !message;
}

function clearAiError() {
  showAiError("");
}

function setAiResultBusy(busy) {
  element("ai-result").setAttribute("aria-busy", busy ? "true" : "false");
}

function renderAiMode() {
  const label = element("ai-mode-label");
  const panel = element("ai-console");
  let mode;
  if (aiStatusFailed && !aiStatus) {
    mode = { label: "AI 状态不可用", state: "error", title: "无法读取 AI 状态，正在重试。" };
  } else {
    mode = describeAiMode(aiStatus);
  }
  const title = aiStatusFailed && aiStatus ? `${mode.title}（状态暂时无法刷新，正在重试）` : mode.title;
  label.textContent = mode.label;
  label.title = title;
  label.dataset.state = mode.state;
  panel.dataset.mode = mode.state;
}

function renderAiStatus() {
  const status = aiStatus;
  const subtitle = element("ai-console-subtitle");
  const modeValue = element("ai-mode-value");
  const modelValue = element("ai-model-value");
  const availabilityValue = element("ai-availability-value");
  const autoValue = element("ai-auto-value");
  const policyValue = element("ai-policy-value");
  const fallbackRow = element("ai-fallback-row");
  const fallbackReason = element("ai-fallback-reason");
  if (!status) {
    subtitle.textContent = "系统管理 Agent 观察遥测并提出建议。处置动作经过策略层校验。";
    modeValue.textContent = aiStatusFailed ? "无法读取" : "读取中…";
    modeValue.dataset.state = aiStatusFailed ? "error" : "loading";
    modelValue.textContent = "—";
    availabilityValue.textContent = aiStatusFailed ? "无法读取" : "—";
    availabilityValue.dataset.state = aiStatusFailed ? "error" : "unknown";
    autoValue.textContent = "—";
    policyValue.textContent = "—";
    fallbackRow.hidden = true;
    fallbackReason.textContent = "—";
    return;
  }
  const modeInfo = describeAiMode(status);
  const availability = describeAiAvailability(status);
  subtitle.textContent = modeInfo.state === "live"
    ? `${providerLabel(status.provider)} 根据遥测提出建议。处置动作经过策略层校验。`
    : modeInfo.state === "fallback"
      ? "真实模型不可用，已回退到确定性 Mock 规则；所有处置动作仍经过策略层校验。"
      : "当前使用确定性 Mock 规则；所有处置动作仍经过策略层校验。";
  modeValue.textContent = modeInfo.state === "live" ? "真实 Agent 模式" : modeInfo.label;
  modeValue.dataset.state = modeInfo.state;
  modelValue.textContent = `${providerLabel(status.provider)} · ${status.model || "—"}`;
  availabilityValue.textContent = availability.label;
  availabilityValue.dataset.state = availability.state;
  autoValue.textContent = status.auto_enabled
    ? `已开启 · 每 ${formatSeconds(status.auto_interval_seconds)} 秒${status.auto_managed ? " · 自动管理当前演示" : ""}`
    : "已关闭";
  policyValue.textContent = status.policy_guard
    ? `已启用 · 置信度阈值 ${status.min_confidence.toFixed(2)}`
    : "未启用";
  const reasonText = status.reason || (modeInfo.state === "fallback" ? "真实模型不可用，已回退到 Mock" : "");
  fallbackRow.hidden = !reasonText;
  fallbackReason.textContent = reasonText || "—";
}

function updateAiStatusNote() {
  const note = element("ai-status-note");
  const message = aiStatusFailed
    ? aiStatus ? "暂时无法读取 AI 状态，显示上次结果，正在重试。" : "暂时无法读取 AI 状态，正在重试。"
    : "";
  if (note.hidden === !message && note.textContent === message) return;
  note.textContent = message;
  note.hidden = !message;
}

function renderAiActionState() {
  const modeButton = element("ai-mode-toggle");
  const settingsLink = element("ai-settings-link");
  const runButton = element("run-ai-analysis");
  const takeoverButton = element("toggle-takeover");
  const demoActive = latest?.active === true;
  const hasRun = demoActive && Boolean(latest?.run_id);
  const knownInactive = Boolean(latest) && latest.active !== true;
  const statusBusy = !aiStatusFailed && aiStatus?.busy === true;
  const running = aiAnalyzing || statusBusy;
  const live = aiStatus?.mode === "live" && aiStatus?.live !== false;
  const publicDemo = aiStatus?.public_demo === true;
  const fallback = Boolean(aiStatus?.fallback)
    || (aiStatus?.requested_mode === "live" && aiStatus?.mode !== "live");
  if (modeButton) {
    modeButton.disabled = !publicDemo && (aiModeBusy || running || !aiStatus || aiStatusFailed);
    modeButton.textContent = aiModeBusy
      ? "切换中…"
      : live
        ? "切回 Mock 模式"
        : fallback
          ? "重试真实 AI 模式"
          : "启动真实 AI 模式";
    modeButton.setAttribute("aria-busy", aiModeBusy ? "true" : "false");
    modeButton.title = publicDemo ? "查看 Windows 桌面版下载方式"
      : live ? "切回确定性 Mock 规则"
        : `切换到 ${providerLabel(aiStatus?.provider)} 模式`;
  }
  if (settingsLink) settingsLink.hidden = publicDemo;
  runButton.disabled = running;
  runButton.textContent = aiAnalyzing ? "分析中…" : statusBusy ? "自动分析中…" : "运行 Agent 分析";
  runButton.setAttribute("aria-busy", running ? "true" : "false");
  runButton.title = knownInactive
    ? "未启动演示时只读分析：Agent 只给出建议，不执行处置。"
    : "分析当前选中的数字孪生装置。";
  takeoverButton.disabled = !hasRun || aiTakeoverBusy;
  takeoverButton.textContent = aiTakeoverBusy ? "处理中…" : aiTakeover ? "恢复 Agent 管理" : "人工接管";
  takeoverButton.title = !demoActive
    ? "启动全系统演示后才能人工接管。"
    : !hasRun
      ? "当前演示缺少运行标识，暂时无法接管。"
      : aiTakeover
        ? "恢复 Agent 自动管理。"
        : "接管后 Agent 仅分析建议，不执行处置。";
  element("ai-takeover-hint").hidden = !aiTakeover;
  element("ai-readonly-hint").hidden = !knownInactive;
}

function renderAiResult(run) {
  const meta = element("ai-result-meta");
  const badges = element("ai-result-badges");
  const reason = element("ai-result-reason");
  const fallbackNote = element("ai-result-fallback");
  const details = element("ai-result-details");
  const findingsBox = element("ai-findings");
  const toolsBox = element("ai-tools");
  const policyBox = element("ai-policy");

  const decision = normalizeDecision(run.decision) || "observe";
  const fallbackReason = asText(run.fallback_reason);
  const source = asText(run.source);
  const fallback = Boolean(run.fallback) || source === "fallback" || Boolean(fallbackReason);
  const trigger = run.trigger === "auto" ? "自动分析" : run.trigger === "manual" ? "手动分析" : "Agent 分析";
  const displaySource = source || (fallback ? "fallback" : run.mode === "live" ? "model" : "mock");
  const clock = formatClock(run.finished_at || run.started_at);
  meta.textContent = [trigger, clock === "—" ? "" : clock].filter(Boolean).join(" · ") || "—";

  badges.replaceChildren();
  const decisionBadge = createNode("span", `ai-badge ai-badge--${decision}`, decisionLabel(decision));
  decisionBadge.title = `Agent 决策：${decisionLabel(decision)}`;
  badges.append(decisionBadge);
  badges.append(createNode("span", "ai-confidence", `置信度 ${formatConfidence(run.confidence)}`));
  badges.append(createNode(
    "span",
    `ai-badge ai-badge--source${fallback ? " ai-badge--fallback" : ""}`,
    `来源：${sourceLabel(displaySource)}`,
  ));
  if (run.takeover) badges.append(createNode("span", "ai-badge ai-badge--takeover", "人工接管中"));

  reason.textContent = asText(run.reason) ? `原因：${asText(run.reason)}` : "原因：本次分析未提供原因说明。";
  fallbackNote.hidden = !fallback;
  fallbackNote.textContent = fallback
    ? `模型不可用，已使用确定性回退：${fallbackReason || "已回退到 Mock 确定性规则"}`
    : "";

  details.replaceChildren();
  const modeText = fallback
    ? "Mock 确定性回退（mock）"
    : run.mode === "live" ? "真实 Agent 模式（live）" : "Mock 模式（mock）";
  appendAiDetail(details, "交接对象", handoffLabel(run.handoff));
  appendAiDetail(details, "事件 ID", run.event_id || "—", "ai-mono");
  appendAiDetail(details, "运行 ID", run.run_id || "未关联演示运行", run.run_id ? "ai-mono" : "");
  appendAiDetail(details, "目标装置", run.target_device_id || "—", "ai-mono");
  appendAiDetail(details, "模式", modeText);
  appendAiDetail(details, "来源", sourceLabel(displaySource));
  appendAiDetail(details, "提供方 / 模型", `${providerLabel(run.provider)} · ${asText(run.model) || "—"}`);
  appendAiDetail(details, "耗时", formatElapsed(run.elapsed_ms));
  appendAiDetail(details, "审计 ID", run.audit_id || "—", "ai-mono");

  findingsBox.replaceChildren();
  const findings = Array.isArray(run.findings)
    ? run.findings.filter(item => item && typeof item === "object")
    : [];
  if (!findings.length) {
    findingsBox.append(createNode("p", "ai-note", "本次分析没有子 Agent 发现。"));
  } else {
    for (const finding of findings) {
      const card = createNode("article", "ai-finding");
      const head = createNode("div", "ai-finding-head");
      head.append(createNode("h5", "ai-finding-role", `${roleLabel(finding.role)} Agent`));
      const findingBadges = createNode("div", "ai-finding-badges");
      const severityKey = normalizeDecision(finding.severity);
      const severity = ["observe", "warn", "protect"].includes(severityKey) ? severityKey : "observe";
      findingBadges.append(createNode(
        "span",
        `ai-badge ai-badge--${severity}`,
        `严重度 ${severityKey ? decisionLabel(severityKey) : "未知"}`,
      ));
      findingBadges.append(createNode("span", "ai-confidence", `置信度 ${formatConfidence(finding.confidence)}`));
      head.append(findingBadges);
      card.append(head);
      const evidence = evidenceList(finding.evidence);
      if (evidence.length) {
        const block = createNode("div", "ai-finding-block");
        block.append(createNode("h6", "ai-finding-label", "证据"));
        const list = createNode("ul", "ai-evidence");
        for (const line of evidence) list.append(createNode("li", "", line));
        block.append(list);
        card.append(block);
      }
      const recommendation = asText(finding.recommendation);
      if (recommendation) {
        const block = createNode("div", "ai-finding-block");
        block.append(createNode("h6", "ai-finding-label", "建议"));
        block.append(createNode("p", "ai-recommendation", recommendation));
        card.append(block);
      }
      findingsBox.append(card);
    }
  }

  toolsBox.replaceChildren();
  const toolCalls = Array.isArray(run.tool_calls)
    ? run.tool_calls.filter(item => item && typeof item === "object")
    : [];
  if (!toolCalls.length) {
    toolsBox.append(createNode("p", "ai-note", "本次分析未调用工具。"));
  } else {
    const list = createNode("ol", "ai-tool-list");
    for (const call of toolCalls) {
      const item = createNode("li", "ai-tool");
      const head = createNode("div", "ai-tool-head");
      const name = asText(call.name) || "未命名工具";
      head.append(createNode("code", "ai-tool-name", name));
      const label = toolLabel(name);
      if (label) head.append(createNode("span", "ai-tool-label", label));
      const kind = toolKind(call);
      const kindTone = kind === "提议" ? "proposed" : kind === "失败" ? "error" : kind === "只读" ? "read" : "ok";
      head.append(createNode("span", `ai-badge ai-badge--${kindTone}`, kind));
      item.append(head);
      const summary = asText(call.summary);
      if (summary) {
        item.append(createNode("p", "ai-tool-summary", summary));
      } else if (call.arguments && typeof call.arguments === "object" && Object.keys(call.arguments).length) {
        item.append(createNode("p", "ai-tool-summary", `参数：${formatArguments(call.arguments)}`));
      }
      list.append(item);
    }
    toolsBox.append(list);
  }

  policyBox.replaceChildren();
  const policy = run.policy && typeof run.policy === "object" ? run.policy : {};
  const policyStatus = asText(policy.status) || "skipped";
  const policyAction = asText(policy.action) || "none";
  const policyCard = createNode("div", "ai-policy-box");
  policyCard.dataset.status = policyStatus;
  const policyHead = createNode("div", "ai-policy-head");
  const statusLabel = policyStatusLabel(policyStatus);
  const statusText = statusLabel === policyStatus ? statusLabel : `${statusLabel}（${policyStatus}）`;
  policyHead.append(createNode("span", `ai-badge ai-badge--${policyTone(policyStatus)}`, `策略状态：${statusText}`));
  const actionLabel = policyActionLabel(policyAction);
  const actionText = actionLabel === policyAction ? actionLabel : `${actionLabel}（${policyAction}）`;
  policyHead.append(createNode("span", "ai-policy-action", `处置动作：${actionText}`));
  policyHead.append(createNode(
    "span",
    "ai-policy-allowed",
    policy.allowed ? "策略层已允许" : "策略层未允许处置",
  ));
  policyCard.append(policyHead);
  const policyMessage = asText(policy.message);
  policyCard.append(createNode(
    "p",
    "ai-policy-message",
    policyMessage ? `策略层说明：${policyMessage}` : "策略层未提供结果说明。",
  ));
  if (policy.event_id) {
    policyCard.append(createNode(
      "p",
      "ai-policy-meta",
      `策略事件 ID：${policy.event_id}${policy.device_id ? ` · 装置 ${policy.device_id}` : ""}`,
    ));
  }
  policyBox.append(policyCard);
}

function adoptAiRun(candidate) {
  if (!shouldAdoptRun(aiCurrentRun, candidate)) return false;
  aiCurrentRun = candidate;
  renderAiResult(candidate);
  element("ai-result").hidden = false;
  element("ai-result-empty").hidden = true;
  return true;
}

function renderAiHistory() {
  const body = element("ai-history-body");
  const count = element("ai-history-count");
  count.textContent = aiRuns.length ? `（${aiRuns.length} 条）` : "";
  body.replaceChildren();
  if (!aiRuns.length) {
    body.append(createNode("p", "ai-note", aiRunsFailed ? "审计记录暂不可用，正在重试。" : "暂无分析审计记录。"));
    return;
  }
  const scroll = createNode("div", "ai-history-scroll");
  const table = createNode("table", "ai-history-table");
  table.append(createNode("caption", "sr-only", "最近 5 条系统管理 Agent 分析审计记录"));
  const head = createNode("thead");
  const headRow = createNode("tr");
  for (const title of ["时间", "决策", "来源", "事件 ID", "策略层"]) {
    const cell = createNode("th", "", title);
    cell.setAttribute("scope", "col");
    headRow.append(cell);
  }
  head.append(headRow);
  const tbody = createNode("tbody");
  for (const run of aiRuns) {
    const row = createNode("tr");
    const timeCell = createNode("td", "ai-history-time", formatClock(run.finished_at || run.started_at));
    timeCell.title = run.finished_at || run.started_at || "";
    row.append(timeCell);
    const decision = normalizeDecision(run.decision) || "observe";
    const decisionCell = createNode("td");
    const decisionBadge = createNode("span", `ai-badge ai-badge--${decision}`, decisionLabel(decision));
    decisionBadge.title = `决策：${decisionLabel(decision)}（${decision}）`;
    decisionCell.append(decisionBadge);
    row.append(decisionCell);
    const source = asText(run.source) || (run.fallback ? "fallback" : "mock");
    const sourceCell = createNode("td", "", sourceLabel(source));
    sourceCell.title = source;
    row.append(sourceCell);
    row.append(createNode("td", "ai-history-event ai-mono", run.event_id || "—"));
    const policy = run.policy && typeof run.policy === "object" ? run.policy : {};
    const status = asText(policy.status) || "skipped";
    const policyCell = createNode("td");
    const policyBadge = createNode("span", `ai-badge ai-badge--${policyTone(status)}`, policyStatusLabel(status));
    policyBadge.title = `策略状态：${policyStatusLabel(status)}（${status}）${policy.message ? ` · ${policy.message}` : ""}`;
    policyCell.append(policyBadge);
    row.append(policyCell);
    tbody.append(row);
  }
  table.append(head, tbody);
  scroll.append(table);
  body.append(scroll);
  if (aiRunsFailed) body.append(createNode("p", "ai-note", "审计记录刷新失败，当前显示上次结果。"));
}

function handleAiStatusFailure() {
  aiStatusFailed = true;
  renderAiMode();
  renderAiStatus();
  updateAiStatusNote();
  renderAiActionState();
}

function refreshAiStatus(force = false) {
  if (aiStatusInFlight) {
    return force ? aiStatusInFlight.then(() => refreshAiStatus(false)) : aiStatusInFlight;
  }
  aiStatusInFlight = (async () => {
    try {
      const payload = await requestAiJson(aiStatusUrl);
      const status = normalizeAiStatus(payload);
      if (!status) throw new Error("AI 状态格式无效。");
      aiStatus = status;
      aiStatusFailed = false;
      if (!aiTakeoverBusy) aiTakeover = status.takeover;
      if (status.last_run) adoptAiRun(status.last_run);
      renderAiMode();
      renderAiStatus();
      updateAiStatusNote();
      renderAiActionState();
      const key = status.last_run ? runKey(status.last_run) : "";
      const changed = Boolean(key) && key !== aiLastStatusRunKey;
      if (key) aiLastStatusRunKey = key;
      if (changed) refreshAiRuns(true);
      else if (Date.now() - aiRunsLastAttemptAt > aiRunsRefreshMs) refreshAiRuns();
      return status;
    } catch {
      handleAiStatusFailure();
      return null;
    } finally {
      aiStatusInFlight = null;
    }
  })();
  return aiStatusInFlight;
}

function refreshAiRuns(force = false) {
  if (aiRunsInFlight) {
    return force ? aiRunsInFlight.then(() => refreshAiRuns(false)) : aiRunsInFlight;
  }
  aiRunsLastAttemptAt = Date.now();
  aiRunsInFlight = (async () => {
    try {
      const payload = await requestAiJson(aiRunsUrl);
      const rawRuns = Array.isArray(payload?.runs) ? payload.runs : Array.isArray(payload) ? payload : [];
      aiRuns = rawRuns.filter(run => run && typeof run === "object").slice(0, aiHistoryLimit);
      aiRunsFailed = false;
      renderAiHistory();
      if (aiRuns.length) adoptAiRun(aiRuns[0]);
      return aiRuns;
    } catch {
      aiRunsFailed = true;
      renderAiHistory();
      return aiRuns;
    } finally {
      aiRunsInFlight = null;
    }
  })();
  return aiRunsInFlight;
}

function scheduleAiPoll(delay = aiStatusPollMs) {
  window.clearTimeout(aiStatusTimer);
  aiStatusTimer = window.setTimeout(pollAiStatus, delay);
}

async function pollAiStatus() {
  window.clearTimeout(aiStatusTimer);
  if (!document.hidden) await refreshAiStatus();
  scheduleAiPoll();
}

async function runAiAnalysis() {
  if (aiAnalyzing || (!aiStatusFailed && aiStatus?.busy)) return;
  aiAnalyzing = true;
  clearAiError();
  setAiResultBusy(true);
  renderAiActionState();
  announceAi("正在运行系统管理 Agent 分析，请稍候。");
  try {
    if (latest?.scenario === "device_monitoring") {
      await postOperation(demoDeviceUrl(latest.run_id, selected, "analysis"), {});
      await refreshReviews();
      element("mission-decisions").scrollIntoView();
      announceAi("已提交分析，方案将在待人工决策区显示。");
      return;
    }
    const body = buildAnalyzeBody({
      deviceId: selected,
      runId: latest?.run_id,
      demoActive: latest?.active === true,
    });
    const result = await requestAiJson(aiAnalyzeUrl, { method: "POST", body });
    if (!aiTakeoverBusy && typeof result.takeover === "boolean") aiTakeover = result.takeover;
    adoptAiRun(result);
    renderAiActionState();
    const confidence = confidenceValue(result.confidence);
    const confidenceText = confidence === null ? "" : `，置信度 ${confidence.toFixed(2)}`;
    const policy = result.policy && typeof result.policy === "object" ? result.policy : null;
    const policyText = policy && asText(policy.status) ? `策略层${policyStatusLabel(policy.status)}。` : "";
    const fallbackText = result.fallback ? "模型不可用，已使用确定性回退。" : "";
    const takeoverText = aiTakeover ? "当前为人工接管，Agent 仅分析建议，不执行处置。" : "";
    announceAi(`Agent 分析完成：${decisionLabel(result.decision)}${confidenceText}。${fallbackText}${policyText}${takeoverText}`);
    await Promise.allSettled([refreshAiStatus(true), refreshAiRuns(true)]);
  } catch (error) {
    showAiError(error && error.message ? error.message : "Agent 分析失败，请稍后重试。");
    announceAi("Agent 分析失败，请查看错误提示。");
  } finally {
    aiAnalyzing = false;
    setAiResultBusy(false);
    renderAiActionState();
  }
}

async function toggleAiTakeover() {
  if (aiTakeoverBusy) return;
  const demoActive = latest?.active === true;
  const runId = latest?.run_id;
  if (!demoActive || !runId) return;
  const next = !aiTakeover;
  aiTakeoverBusy = true;
  clearAiError();
  renderAiActionState();
  try {
    const response = await requestAiJson(aiTakeoverUrl, {
      method: "POST",
      body: { run_id: runId, active: next },
    });
    aiTakeover = typeof response.takeover === "boolean" ? response.takeover : next;
    renderAiActionState();
    const message = asText(response.message)
      || (aiTakeover ? "已进入人工接管：Agent 仅分析建议，不执行处置。" : "已恢复 Agent 管理。");
    announceAi(message);
    await refreshAiStatus(true);
  } catch (error) {
    showAiError(error && error.message ? error.message : "切换人工接管失败，请稍后重试。");
    announceAi("切换人工接管失败，请查看错误提示。");
  } finally {
    aiTakeoverBusy = false;
    renderAiActionState();
  }
}

async function toggleAiMode() {
  if (aiStatus?.public_demo) {
    element("ai-download-note").hidden = false;
    return;
  }
  if (aiModeBusy || !aiStatus || aiAnalyzing || (!aiStatusFailed && aiStatus.busy)) return;
  const target = aiStatus.mode === "live" ? "mock" : "live";
  aiModeBusy = true;
  clearAiError();
  renderAiActionState();
  announceAi(target === "live" ? "正在切换到真实 AI 模式，请稍候。" : "正在切换到 Mock 模式。");
  try {
    const payload = await requestAiJson(aiModeUrl, { method: "POST", body: { mode: target } });
    const status = normalizeAiStatus(payload);
    if (!status) throw new Error("AI 模式切换返回了无法识别的数据。");
    aiStatus = status;
    aiStatusFailed = false;
    if (!aiTakeoverBusy) aiTakeover = status.takeover;
    if (status.last_run) adoptAiRun(status.last_run);
    renderAiMode();
    renderAiStatus();
    updateAiStatusNote();
    announceAi(target === "live" ? "已切换到真实 AI 模式。" : "已切换到 Mock 模式。");
    refreshAiRuns(true);
  } catch (error) {
    showAiError(error && error.message ? error.message : "切换 AI 模式失败，请稍后重试。");
    announceAi("切换 AI 模式失败，请查看错误提示。");
    await refreshAiStatus(true);
  } finally {
    aiModeBusy = false;
    renderAiActionState();
  }
}

function startAiConsole() {
  renderAiMode();
  renderAiStatus();
  updateAiStatusNote();
  renderAiActionState();
  if (!document.hidden) {
    refreshAiStatus();
    refreshAiRuns();
  }
  scheduleAiPoll();
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) scheduleAiPoll(0);
  });
}

if (typeof document !== "undefined") {
renderFrcTimeline = mountFrcTimeline();
refreshReviews = mountReviews({
  openReplay(review) {
    if (!latest) return;
    selectDevice(review.device_id);
    replayEventId = review.event_id;
    renderEvents(latest, review.device_id);
    seek(0);
    view = "replay";
    updateUrl();
    showView();
    window.scrollTo(0, 0);
  },
});
selector.addEventListener("change", () => selectDevice(selector.value));
for (const button of document.querySelectorAll("[data-view]")) {
  button.addEventListener("click", () => {
    stopReplay();
    if (replayEventId) {
      replayEventId = null;
      replayIndex = 0;
      if (latest) renderEvents(latest, selected);
    }
    view = button.dataset.view;
    updateUrl();
    showView();
    window.scrollTo(0, 0);
  });
}
element("replay-prev").addEventListener("click", () => seek(replayIndex - 1));
element("replay-next").addEventListener("click", () => seek(replayIndex + 1));
element("replay-range").addEventListener("input", event => seek(event.target.valueAsNumber));
element("replay-play").addEventListener("click", () => {
  if (replayTimer) {
    stopReplay();
    return;
  }
  if (replayIndex >= recordedEvents.length - 1) seek(0);
  element("replay-play").textContent = "暂停回放";
  replayTimer = window.setInterval(() => {
    replayIndex++;
    renderReplay(currentDevice());
    if (replayIndex >= recordedEvents.length - 1) stopReplay();
  }, 1100);
});
element("export-events").addEventListener("click", () => {
  const device = currentDevice();
  const record = { run_id: latest.run_id, device, events: recordedEvents };
  const url = URL.createObjectURL(new Blob([JSON.stringify(record, null, 2)], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = `fas-${device.id}-events.json`;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
});
element("run-ai-analysis").addEventListener("click", runAiAnalysis);
element("toggle-takeover").addEventListener("click", toggleAiTakeover);
element("ai-mode-toggle").addEventListener("click", toggleAiMode);

showView();
startAiConsole();
connectDemo({
  readUrl: api,
  commandUrl: (action, snapshot) =>
    `${api}/${encodeURIComponent(selected)}/${action}?run_id=${encodeURIComponent(snapshot.run_id)}&severity=${severity.value}`,
  controls: { "tearing-mode": fault }, render, status: element("live-error"),
});
}
