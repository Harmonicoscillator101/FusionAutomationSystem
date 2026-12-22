import { phases } from "../device-phases.js";

const element = id => document.getElementById(id);
const power = value => value === null || value === undefined ? "—" : `${Number(value).toFixed(3)} MW`;
const modeLabel = mode => ({ preset: "预设需求", manual: "手动需求" })[mode] ?? "";
const cards = new Map();
const deviceList = element("supply-devices");
const diagram = element("supply-diagram");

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
  fault.textContent = " · 撕裂模保护";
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

function render(data) {
  const active = Boolean(data.active);
  element("supply-state").textContent = active
    ? `全系统演示运行中 · ${Number(data.elapsed_seconds).toFixed(1)} 演示秒`
    : "待启动 · 显示数字孪生当前净出力";
  const point = data.virtual_grid_point;
  const city = data.city;
  diagram.toggleAttribute("data-flowing", active && point.supply_mw > 0);
  element("supply-total").textContent = active ? power(point.supply_mw) : "—";
  element("city-demand-metric").textContent = active ? power(city.demand_mw) : "—";
  element("supply-gap").textContent = active ? power(city.shortfall_mw) : "—";
  element("supply-gap").classList.toggle("alert", active && city.shortfall_mw > 0.0005);
  const risk = active ? data.risk : null;
  const riskLabel = element("supply-risk");
  riskLabel.textContent = active ? ({ protection: "保护降功率", warning: "撕裂模预警" }[risk.state] ?? "监测中") : "—";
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
    ? `${modeLabel(city.demand_mode)} · 缺口 ${power(city.shortfall_mw)}`
    : "演示未启动，等待首页设置需求";
  element("supply-note").textContent = active && risk.event
    ? `风险摘要：${risk.summary}`
    : active
      ? "电网层直接汇总数字孪生上报的实时净出力，需求在首页设定后保持固定。"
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
    error.textContent = failure.message || "供电图数据暂不可用。";
    error.hidden = false;
  }
  window.setTimeout(refresh, 500);
}

refresh();
