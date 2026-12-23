import { phases } from "../device-phases.js";
import { postOperation } from "../operations.js";

const element = id => document.getElementById(id);
const power = value => value === null || value === undefined ? "—" : `${Number(value).toFixed(3)} MW`;
const modeLabel = mode => ({ preset: "预设需求", manual: "手动需求" })[mode] ?? "";
const cards = new Map();
const deviceList = element("supply-devices");
const diagram = element("supply-diagram");
const demandForm = element("demand-control");
const demandInput = element("city-demand-input");
const demandSubmit = demandForm.querySelector("button");
let currentRun;
let editingDemand = false;
let submittingDemand = false;

demandInput.addEventListener("input", () => { editingDemand = true; });
demandForm.addEventListener("submit", async event => {
  event.preventDefault();
  if (!currentRun || submittingDemand) return;
  const runId = currentRun;
  submittingDemand = true;
  demandSubmit.disabled = true;
  const status = element("city-demand-status");
  try {
    await postOperation(`/api/demo/${encodeURIComponent(runId)}/demand`, { demand_mw: demandInput.valueAsNumber });
    editingDemand = false;
    status.textContent = "需求已更新。Agent 方案将在 AI Mission 中显示。";
  } catch (error) {
    status.textContent = error.message;
  } finally {
    submittingDemand = false;
    demandSubmit.disabled = !currentRun;
  }
});

function deviceCard(device) {
  const card = document.createElement("article");
  card.className = "device-card";
  const title = document.createElement("h3");
  const link = document.createElement("a");
  link.href = `/digital-twin/${encodeURIComponent(device.id)}`;
  link.textContent = device.name;
  title.append(link);
  const meta = document.createElement("p");
  meta.className = "device-meta";
  const phase = document.createElement("span");
  const fault = document.createElement("em");
  fault.textContent = " · 保护/暂停";
  meta.append(phase, fault);
  const net = document.createElement("div");
  net.className = "device-net";
  const value = document.createElement("span");
  const label = document.createElement("small");
  label.textContent = "实时净出力";
  net.append(value, label);
  card.append(title, meta, net);
  return { card, link, phase, fault, value };
}

function renderDevices(devices) {
  const present = new Set(devices.map(device => device.id));
  for (const [id, { card }] of cards) {
    if (present.has(id)) continue;
    card.remove();
    cards.delete(id);
  }

  let nextCard = deviceList.firstElementChild;
  for (const device of devices) {
    if (!cards.has(device.id)) cards.set(device.id, deviceCard(device));
    const { card, link, phase, fault, value } = cards.get(device.id);
    card.classList.toggle("fault", Boolean(device.fault));
    fault.hidden = !device.fault;
    if (link.textContent !== device.name) link.textContent = device.name;
    phase.textContent = `${device.type_label} · ${phases[device.phase] ?? device.phase}`;
    value.textContent = power(device.net_mwe);
    if (card !== nextCard) deviceList.insertBefore(card, nextCard);
    nextCard = card.nextElementSibling;
  }
}

function renderStorage(storage, active) {
  const balance = element("storage-soc");
  balance.value = storage.soc;
  balance.low = storage.low_soc_threshold;
  element("storage-energy").textContent =
    `${(storage.energy_mwh * 1000).toFixed(2)} / ${(storage.capacity_mwh * 1000).toFixed(2)} kWh`;
  const { fusion_charge_mw: charge, recovery_mw: recovery, discharge_mw: discharge } = storage;
  element("storage-flow").textContent = !active ? "待启动" :
    discharge > 0 ? `向城市补供 ${power(discharge)}` :
    charge + recovery > 0 ? `余电充入 ${power(charge)} · 模拟慢充 ${power(recovery)}` :
    storage.soc === 1 ? "库存已满" : "待命";
  const warning = element("storage-warning");
  const message = active ? ({ low: "电力子 Agent · 库存不足", empty: "电力子 Agent · 库存耗尽" }[storage.status] ?? "") : "";
  if (warning.textContent !== message) warning.textContent = message;
}

function render(data) {
  const active = Boolean(data.active);
  const runId = active ? data.run_id : null;
  if (runId !== currentRun) {
    currentRun = runId;
    editingDemand = false;
  }
  demandInput.disabled = !currentRun;
  demandSubmit.disabled = !currentRun || submittingDemand;
  if (!editingDemand) demandInput.value = active ? data.city.demand_mw : "";
  element("supply-state").textContent = active
    ? `全系统演示运行中 · ${Number(data.elapsed_seconds).toFixed(1)} 演示秒`
    : "待启动 · 显示数字孪生当前净出力";
  const point = data.virtual_grid_point;
  const city = data.city;
  diagram.toggleAttribute("data-flowing", active && point.supply_mw > 0);
  diagram.toggleAttribute("data-serving", active && city.served_mw > 0);
  element("supply-total").textContent = active ? power(city.served_mw) : "—";
  renderStorage(data.storage, active);
  element("city-demand-metric").textContent = active ? power(city.demand_mw) : "—";
  element("supply-gap").textContent = active ? power(city.shortfall_mw) : "—";
  element("supply-gap").classList.toggle("alert", active && city.shortfall_mw > 0.0005);
  const risk = active ? data.risk : null;
  const riskLabel = element("supply-risk");
  riskLabel.textContent = active ? (risk.event ? risk.summary : "监测中") : "—";
  riskLabel.classList.toggle("alert", risk?.state === "protection");
  riskLabel.classList.toggle("warning", risk?.state === "warning");

  element("device-count").textContent = `${data.devices.length} 台`;
  renderDevices(data.devices);
  element("vpp-name").textContent = point.name;
  element("vpp-supply").textContent = active ? power(point.supply_mw) : "—";
  element("vpp-detail").textContent = `汇总 ${point.device_count} 台装置的实时净出力`;
  element("city-name").textContent = city.name;
  element("city-demand").textContent = active ? power(city.demand_mw) : "—";
  const cityNode = element("city-demand").closest(".grid-node");
  cityNode.classList.toggle("shortfall", active && city.shortfall_mw > 0.0005);
  element("city-detail").textContent = active
    ? `${modeLabel(city.demand_mode)} · 实供 ${power(city.served_mw)} · 缺口 ${power(city.shortfall_mw)}`
    : "演示未启动，等待首页设置需求";
  element("supply-note").textContent = active && risk.event
    ? `风险摘要：${risk.summary}`
    : active
      ? "聚变净出力优先供应城市。余电充入库存，出力不足时由库存补供。"
      : "启动首页全系统演示后，供电图随装置工况和虚拟并网点出力实时更新。";
}

async function refresh() {
  const error = element("supply-error");
  try {
    const response = await fetch("/api/demo/supply", { cache: "no-store" });
    if (!response.ok) throw new Error("供电图数据暂不可用。");
    render(await response.json());
    error.hidden = true;
  } catch (failure) {
    diagram.removeAttribute("data-flowing");
    diagram.removeAttribute("data-serving");
    error.textContent = failure.message || "供电图数据暂不可用。";
    error.hidden = false;
  }
  window.setTimeout(refresh, 500);
}

refresh();
