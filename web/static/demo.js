import { connectDemo } from "./demo-client.js";
import { phases } from "./device-phases.js";
import { canvasFrame, path } from "./tokamak/section.js";
import { postOperation } from "./operations.js";

const element = id => document.getElementById(id);
const controls = {
  start: element("demo-start"), stop: element("demo-stop"),
};
const aiMode = element("home-ai-select");
const aiModeNote = element("home-ai-mode");
const canvas = element("demo-power-chart");
const power = value => value.toFixed(3) + " MW";
const deviceRows = new Map();
const riskStateLabels = { normal: "正常", watch: "关注", warning: "预警", protection: "保护", unknown: "未知" };
let state;
let aiStatus;

function describeHomeAiMode(status) {
  if (!status || typeof status !== "object") return null;
  const mode = status.mode === "live" ? "live" : status.mode === "mock" ? "mock" : "";
  if (!mode) return null;
  const provider = typeof status.provider === "string" && status.provider.trim()
    ? (status.provider.trim().toLowerCase() === "deepseek" ? "DeepSeek" : status.provider.trim())
    : "DeepSeek";
  const model = typeof status.model === "string" && status.model.trim() ? status.model.trim() : "deepseek-flash";
  const reason = typeof status.reason === "string" ? status.reason.trim() : "";
  const fallback = Boolean(status.fallback)
    || (status.requested_mode === "live" && mode !== "live")
    || (mode === "live" && (status.configured === false || status.live === false));
  if (mode === "live" && !fallback && status.configured !== false && status.live !== false) {
    return {
      state: "live",
      note: `真实 Agent 模式：${provider} · ${model}`,
      warning: false,
    };
  }
  if (fallback) {
    return {
      state: "fallback",
      note: `Mock 确定性回退：${reason || "真实模型不可用"}`,
      warning: true,
    };
  }
  return {
    state: "mock",
    note: "当前由 Mock 规则生成分析方案。",
    warning: false,
  };
}

function renderHomeAiMode() {
  const mode = describeHomeAiMode(aiStatus);
  if (!mode) return;
  const fallback = state?.active && state.decision_fallback;
  const note = fallback ? `本轮已回退至 Mock：${fallback}` : mode.note;
  if (aiModeNote.textContent !== note) aiModeNote.textContent = note;
  aiModeNote.dataset.aiState = fallback ? "fallback" : mode.state;
  aiModeNote.classList.toggle("demo-warning", Boolean(fallback || mode.warning));
  aiMode.value = aiStatus.mode;
}

async function loadHomeAiMode() {
  try {
    const response = await fetch("/api/ai/status", { cache: "no-store" });
    if (!response.ok) throw new Error("无法读取 AI 模式");
    aiStatus = await response.json();
    renderHomeAiMode();
    aiMode.disabled = false;
  } catch {
    aiModeNote.textContent = "暂时无法读取 AI 模式。";
  }
}

function drawGridHistory(grid, faultTime) {
  const { context: ctx, width, height } = canvasFrame(canvas);
  if (!width || !height || !grid.history.length) return;
  const last = grid.history.at(-1)[0];
  const from = Math.max(0, last - 90);
  const to = Math.max(last, 15);
  const maxPower = Math.max(grid.demand_mw, ...grid.history.map(([, output, demand]) => Math.max(output, demand)));
  const yMax = Math.max(1, Math.ceil(maxPower < Number.MAX_VALUE / 1.1 ? maxPower * 1.1 : maxPower));
  const project = ([t, p]) => [
    40 + (width - 58) * (t - from) / (to - from), height - 27 - (height - 47) * (p / yMax),
  ];
  ctx.font = "11px system-ui";
  const colors = getComputedStyle(canvas);
  ctx.fillStyle = colors.getPropertyValue("--muted").trim();
  ctx.strokeStyle = colors.getPropertyValue("--line-2").trim();
  ctx.textAlign = "right";
  for (const value of [0, yMax / 2, yMax]) {
    const [x, y] = project([from, value]);
    path(ctx, [[x, y], [width - 18, y]], false);
    ctx.stroke();
    ctx.fillText(String(value), x - 6, y + 4);
  }
  ctx.fillText("MW", 33, 15);
  ctx.textAlign = "left";
  ctx.fillText(`${from.toFixed(0)} s`, 40, height - 9);
  ctx.textAlign = "right";
  ctx.fillText(`${to.toFixed(0)} 演示秒`, width - 18, height - 9);

  ctx.setLineDash([5, 4]);
  ctx.strokeStyle = colors.getPropertyValue("--amber").trim();
  const demandSteps = [[from, grid.history[0][2]]];
  for (const [index, [time, , demand]] of grid.history.entries()) {
    if (index > 0 && demand !== grid.history[index - 1][2]) {
      demandSteps.push([time, grid.history[index - 1][2]], [time, demand]);
    }
  }
  demandSteps.push([last, grid.demand_mw]);
  path(ctx, demandSteps.map(project), false);
  ctx.stroke();
  ctx.setLineDash([]);
  ctx.lineWidth = 2;
  ctx.strokeStyle = colors.getPropertyValue("--accent").trim();
  path(ctx, grid.history.map(project), false);
  ctx.stroke();
  if (faultTime !== null && faultTime >= from) {
    const [x, y] = project([faultTime, 0]);
    ctx.strokeStyle = colors.getPropertyValue("--red").trim();
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 3]);
    path(ctx, [[x, 19], [x, y]], false);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = colors.getPropertyValue("--red").trim();
    ctx.textAlign = x < width - 73 ? "left" : "right";
    ctx.fillText("撕裂模", x + (x < width - 73 ? 4 : -4), 15);
  }
  canvas.setAttribute("aria-label", `装置实时净出力 ${power(grid.generation_mw)}，城市用电需求 ${power(grid.demand_mw)}`);
}

function renderDevices(devices, active) {
  const table = element("overview-devices");
  const present = new Set();
  for (const device of devices) {
    present.add(device.id);
    if (!deviceRows.has(device.id)) {
      const row = table.insertRow();
      const heading = document.createElement("th");
      const link = document.createElement("a");
      link.href = `/digital-twin/${device.id}`;
      link.textContent = device.name;
      heading.scope = "row";
      heading.append(link);
      row.append(heading);
      deviceRows.set(device.id, { row, type: row.insertCell(), phase: row.insertCell(), risk: row.insertCell(), output: row.insertCell() });
    }
    const cells = deviceRows.get(device.id);
    cells.type.textContent = device.type_label;
    cells.phase.textContent = active ? `${phases[device.phase]}${device.fault ? " · 保护/暂停" : ""}` : "—";
    cells.phase.classList.toggle("demo-alert", Boolean(device.fault));
    const risk = device.risk_summary || {};
    const riskState = active ? (risk.state || "normal") : "";
    cells.risk.textContent = active ? `${riskStateLabels[riskState] || riskState}${risk.active_count ? ` · ${risk.highest_risk_label}` : ""}` : "—";
    cells.risk.className = riskState ? `risk-${riskState}` : "";
    cells.output.textContent = active ? power(device.net_mwe) : "—";
  }
  for (const [id, cells] of deviceRows) {
    if (present.has(id)) continue;
    cells.row.remove();
    deviceRows.delete(id);
  }
}

function render(snapshot, pending) {
  state = snapshot;
  const { active, run_id: runId, grid, risk } = snapshot;
  element("demo-state").textContent = active ? "正在运行 · " + snapshot.elapsed_seconds.toFixed(1) + " 演示秒" :
    runId ? "演示已结束" : "待启动";
  controls.start.hidden = active;
  controls.start.disabled = pending;
  controls.stop.hidden = !active;
  controls.stop.disabled = pending;
  element("demo-telemetry").hidden = !active;
  renderDevices(snapshot.devices, active);

  element("demo-generation").textContent = active ? power(grid.generation_mw) : "—";
  element("demo-demand").textContent = active ? power(grid.demand_mw) : "—";
  const gap = element("demo-gap");
  gap.textContent = active ? power(grid.shortfall_mw) : "—";
  gap.classList.toggle("demo-alert", active && grid.shortfall_mw > 0.0005);
  const riskLabel = element("demo-risk");
  const protection = active && risk.state === "protection";
  const warning = active && risk.state === "warning";
  riskLabel.textContent = active ? (protection || warning || risk.state === "watch" ? risk.summary : "监测中") : "—";
  riskLabel.title = active ? (risk.summary || "") : "";
  riskLabel.classList.toggle("demo-alert", protection);
  riskLabel.classList.toggle("demo-warning", warning);
  if (active) {
    element("demo-balance").textContent =
      `总毛功率 ${power(grid.gross_mwe)} · 库存补供 ${power(grid.storage.discharge_mw)} · 城市实际获供 ${power(grid.served_mw)}`;
    drawGridHistory(grid, risk.fault_time_seconds);
  }
}

aiMode.addEventListener("change", async () => {
  aiMode.disabled = true;
  try {
    aiStatus = await postOperation("/api/ai/mode", { mode: aiMode.value });
    renderHomeAiMode();
  } catch (error) {
    aiMode.value = aiStatus?.mode ?? "mock";
    aiModeNote.textContent = error.message;
  } finally {
    aiMode.disabled = false;
  }
});
window.addEventListener("focus", loadHomeAiMode);
loadHomeAiMode();
connectDemo({
  controls, render, status: element("demo-error"),
  commandUrl(action, snapshot) {
    if (action === "start") return "/api/demo/start";
    return `/api/demo/${snapshot.run_id}/${action}`;
  },
  commandBody(action) {
    if (action === "start") return { scenario: "device_monitoring" };
  },
});
new ResizeObserver(() => {
  if (state?.active) drawGridHistory(state.grid, state.risk.fault_time_seconds);
}).observe(canvas);
