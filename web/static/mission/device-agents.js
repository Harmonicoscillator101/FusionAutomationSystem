import { connectDemo } from "../demo-client.js";
import { phases } from "../device-phases.js";

const element = id => document.getElementById(id);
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

const query = new URLSearchParams(window.location.search);
let selected = query.get("device");
let view = Object.hasOwn(viewNames, query.get("view")) ? query.get("view") : "live";
let latest;
let pending = false;
let catalogKey;
let eventKey;
let recordedEvents = [];
let replayIndex = 0;
let replayTimer;
const cards = new Map();
const deviceButtons = new Map();

function renderParameters(list, parameters) {
  list.replaceChildren(...Object.entries(parameters).map(([key, value]) => {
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

function renderEvents(snapshot, deviceId) {
  const key = `${snapshot.run_id}/${deviceId}/${snapshot.events.length}`;
  if (key === eventKey) return;
  eventKey = key;
  recordedEvents = snapshot.events.filter(event => event.device_id === deviceId);
  element("live-events-empty").hidden = Boolean(recordedEvents.length);
  element("event-count").textContent = `${recordedEvents.length} 条`;
  element("open-replay").disabled = !recordedEvents.length;
  element("export-events").disabled = !recordedEvents.length;
  element("live-events").replaceChildren(...recordedEvents.map(event => {
    const item = document.createElement("li");
    const time = document.createElement("span");
    time.textContent = `${event.time_seconds.toFixed(1)} 演示秒`;
    const actor = document.createElement("strong");
    actor.textContent = event.source ? `${event.actor} · ${eventSources[event.source]}` : event.actor;
    const detail = document.createElement("span");
    detail.textContent = event.event;
    item.append(time, actor, detail);
    return item;
  }));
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
  if (!event) return;
  element("replay-time").textContent = `${event.time_seconds.toFixed(1)} 演示秒`;
  element("replay-title").textContent = event.source ? `${event.actor} · ${eventSources[event.source]}` : event.actor;
  element("replay-detail").textContent = event.event;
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
  if (selected !== id) seek(0);
  selected = id;
  updateUrl();
  render(latest, pending);
}

function render(snapshot, busy) {
  latest = snapshot;
  pending = busy;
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
  renderChildren(plasma.children);
  for (const entry of snapshot.devices) {
    const { button, status } = deviceButtons.get(entry.device.id);
    if (entry.device.id === selected) button.setAttribute("aria-current", "true");
    else button.removeAttribute("aria-current");
    const protection = entry.plasma.status === "protecting";
    status.textContent = protection ? "保护" : entry.tearing_warning ? "预警" : phases[entry.phase];
    status.classList.toggle("warning", protection || entry.tearing_warning);
  }
  const previousEventKey = eventKey;
  renderEvents(snapshot, selected);
  if (eventKey !== previousEventKey) {
    replayIndex = Math.min(replayIndex, Math.max(0, recordedEvents.length - 1));
    if (view === "replay") renderReplay(device);
  }

  const activeTokamak = snapshot.active && device.type === "tokamak";
  const manual = activeTokamak && snapshot.scenario === "manual" && !snapshot.protection_used;
  element("fault-controls").hidden = !manual;
  severity.options[0].disabled = frame.tearing_warning;
  if (frame.tearing_warning) severity.value = "protection";
  severity.disabled = busy || !frame.can_inject_tearing_mode;
  fault.disabled = busy || !frame.can_inject_tearing_mode;
  const hint = element("fault-hint");
  hint.hidden = !activeTokamak;
  if (snapshot.scenario === "auto_tearing_mode") {
    hint.textContent = "托卡马克 01 进入平顶后，Agent 根据 Mock 信号自动预警和保护。";
  } else if (snapshot.protection_used) {
    hint.textContent = "本轮保护已触发。重新启动演示可再测试一次。";
  } else if (frame.tearing_warning) {
    hint.textContent = "轻度预警期间保持当前工况，可升级为严重异常。";
  } else {
    hint.textContent = "平顶期可触发撕裂模。轻度异常只上报，严重异常触发保护。";
  }
}

selector.addEventListener("change", () => selectDevice(selector.value));
for (const button of document.querySelectorAll("[data-view]")) {
  button.addEventListener("click", () => {
    stopReplay();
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

showView();
connectDemo({
  readUrl: api,
  commandUrl: (action, snapshot) =>
    `${api}/${encodeURIComponent(selected)}/${action}?run_id=${encodeURIComponent(snapshot.run_id)}&severity=${severity.value}`,
  controls: { "tearing-mode": fault }, render, status: element("live-error"),
});
