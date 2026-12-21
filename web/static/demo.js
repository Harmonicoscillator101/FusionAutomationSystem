import { connectDemo } from "./demo-client.js";
import { phases } from "./device-phases.js";
import { canvasFrame, path } from "./tokamak/section.js";

const element = id => document.getElementById(id);
const controls = { start: element("demo-start"), stop: element("demo-stop"), demand: element("demo-apply-demand") };
const demandMode = element("demand-mode");
const demandInput = element("demand-input");
const scenario = element("demo-scenario");
const canvas = element("demo-power-chart");
const power = value => value.toFixed(3) + " MW";
const deviceRows = new Map();
let state;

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
  ctx.strokeStyle = colors.getPropertyValue("--cyan").trim();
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
      deviceRows.set(device.id, { row, type: row.insertCell(), phase: row.insertCell(), output: row.insertCell() });
    }
    const cells = deviceRows.get(device.id);
    cells.type.textContent = device.type_label;
    cells.phase.textContent = active ? `${phases[device.phase]}${device.fault ? " · 撕裂模" : ""}` : "—";
    cells.phase.classList.toggle("demo-alert", Boolean(device.fault));
    cells.output.textContent = active ? power(device.net_mwe) : "—";
  }
  for (const [id, cells] of deviceRows) {
    if (present.has(id)) continue;
    cells.row.remove();
    deviceRows.delete(id);
  }
}

function renderDemandSettings(snapshot, pending) {
  if (snapshot.active && (!state?.active || state.run_id !== snapshot.run_id)) {
    demandMode.value = snapshot.grid.demand_mode;
    if (snapshot.grid.demand_mode === "manual") demandInput.value = snapshot.grid.demand_mw;
  }
  const manual = demandMode.value === "manual";
  demandMode.disabled = pending;
  demandInput.disabled = pending;
  element("demand-input-label").hidden = !manual;
  controls.demand.hidden = !snapshot.active;
  controls.demand.disabled = pending;
  element("demand-hint").textContent = !snapshot.active && !manual ?
    `预设 ${power(snapshot.preset_demand_mw)}，取当前装置预计净出力的 95%（托卡马克按平顶估算）。` :
    manual ? "手动需求以 MW 输入，范围 0–1000 MW。" : "更新预设时，取当时总净出力的 95%。";
}

function render(snapshot, pending) {
  renderDemandSettings(snapshot, pending);
  state = snapshot;
  const { active, run_id: runId, grid, risk } = snapshot;
  if (active) scenario.value = snapshot.scenario;
  scenario.disabled = active || pending;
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
  riskLabel.textContent = active ? (protection || warning ? risk.summary : "监测中") : "—";
  riskLabel.title = active ? (risk.summary || "") : "";
  riskLabel.classList.toggle("demo-alert", protection);
  riskLabel.classList.toggle("demo-warning", warning);
  if (active) {
    element("demo-balance").textContent =
      `总毛功率 ${power(grid.gross_mwe)} · 总净出力为各装置实时净出力直接汇总（虚拟并网点）`;
    drawGridHistory(grid, risk.fault_time_seconds);
  }
}

demandMode.addEventListener("change", () => renderDemandSettings(state, false));
connectDemo({
  controls, render, status: element("demo-error"),
  commandBody(action) {
    if (action === "stop") return undefined;
    const settings = action === "start" ? { scenario: scenario.value } : {};
    if (demandMode.value === "preset") return settings;
    const value = demandInput.valueAsNumber;
    if (!Number.isFinite(value) || value < 0 || value > 1000) throw new Error("请输入 0 到 1000 之间的用电需求。");
    return { ...settings, demand_mw: value };
  },
});
new ResizeObserver(() => {
  if (state?.active) drawGridHistory(state.grid, state.risk.fault_time_seconds);
}).observe(canvas);
