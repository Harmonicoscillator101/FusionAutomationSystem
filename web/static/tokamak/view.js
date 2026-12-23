import { fuels, layers } from "./model.js";
import { drawSection } from "./section.js";
import { drawAxisymmetricOrbit } from "./orbit.js";
import { mountPulse } from "./pulse.js";
import { createStellaratorView } from "../stellarator/view.js";
import { createFrcView } from "../frc/view.js";
import { mountOperations } from "./device-operations.js";

const element = id => document.getElementById(id);
const orbit = document.getElementById("orbit");
const section = document.getElementById("cross-section");
const cutaway = document.getElementById("cutaway");
const overlay = document.getElementById("coils");
const initialView = { yaw: 0.12, pitch: 0.49, zoom: 1 };

function constrainView(view) {
  view.pitch = Math.min(1.5, Math.max(-1.5, view.pitch));
  view.zoom = Math.min(2.7, Math.max(0.55, view.zoom));
}

function formatPower(mw) {
  if (mw < 0.001) return `${(mw * 1e6).toPrecision(3)} W`;
  if (mw < 1) return `${(mw * 1e3).toPrecision(3)} kW`;
  return `${mw.toPrecision(3)} MW`;
}

const formatInput = value => Number(value.toFixed(2)).toString();
const inputUnits = { te: "keV", ti: "keV", ne: "× 10¹⁹ m⁻³" };
const riskLabels = { normal: "正常", watch: "关注", warning: "预警", protection: "保护", unknown: "未知" };

function updateParameters(data, model, settings, outputs, pulse) {
  const selected = settings.fuel;
  const active = fuels[selected];
  const currentFuel = element("current-fuel");
  currentFuel.textContent = `${pulse ? "设定燃料" : "当前燃料"} ${active.name}`;
  currentFuel.hidden = false;
  for (const [key, power] of Object.entries(outputs.by_fuel)) {
    const row = element(`power-${key}`);
    row.querySelector("small").hidden = key !== selected;
    row.querySelector("small").textContent = pulse ? "设定" : "当前";
    row.classList.toggle("selected", key === selected);
    // Columns are in MW and MWe. Use scientific notation for values below 0.001.
    const number = value => value === 0 ? "0" : value < 0.001 ? value.toExponential(2) : value.toPrecision(3);
    row.cells[1].textContent = number(power.fusion_mw);
    row.cells[2].textContent = number(power.gross_electric_mwe);
  }
  const rows = [
    ["主反应", active.reaction, "所选燃料"],
    ["中心电子温度 Tₑ", `${formatInput(settings.te)} keV`, pulse ? "设定值" : "装置输入"],
    ["中心离子温度 Tᵢ", `${formatInput(settings.ti)} keV`, pulse ? "设定值" : "装置输入"],
    ["中心电子密度 nₑ", `${formatInput(settings.ne)} × 10¹⁹ m⁻³`, pulse ? "设定值" : "装置输入"],
    ["电子热扩散系数 χₑ", "0.35–1.50 m²/s", "示例设定"],
    ["等离子体热储能", `${outputs.plasma_thermal_energy_mj.toPrecision(3)} MJ`, "体积分"],
    ["主反应中子功率", formatPower(outputs.neutron_mw), "体积分"],
    ...model.parameters.map(([name, value, source]) => [name, value, source ?? model.sourceLabel]),
    ["等离子体体积", `${data.volumeByFluxM3.reduce((a, b) => a + b, 0).toFixed(2)} m³`, "平衡几何积分"],
  ];
  element("parameter-values").replaceChildren(...rows.map(([name, value, source]) => {
    const row = document.createElement("tr");
    const heading = document.createElement("th");
    heading.scope = "row";
    heading.textContent = name;
    row.append(heading);
    row.insertCell().textContent = value;
    row.insertCell().textContent = source;
    return row;
  }));
}

function updateRisks(state) {
  const panel = element("risk-panel");
  panel.hidden = false;
  const summary = state.risk_summary || {};
  const summaryLabel = summary.protection_locked ? "保护锁定中" : riskLabels[summary.state] || "监测中";
  element("risk-summary").textContent = `${summaryLabel} · ${summary.active_count || 0}/${summary.risk_count || 0} 项关注`;
  element("risk-list").replaceChildren(...(state.risks || []).map(risk => {
    const card = document.createElement("article");
    const state = risk.protection_locked ? "protection" : risk.state;
    card.className = `risk-card risk-card--${state}`;
    const heading = document.createElement("div");
    heading.className = "risk-card-heading";
    const title = document.createElement("strong");
    title.textContent = risk.label;
    const badge = document.createElement("span");
    badge.className = "risk-badge";
    badge.textContent = risk.protection_locked ? "保护锁定中" : riskLabels[state] || state;
    heading.append(title, badge);
    const value = document.createElement("p");
    value.className = "risk-value";
    value.textContent = risk.value == null ? "暂无实际信号" :
      `实际 ${Number(risk.value).toFixed(3)} ${risk.unit} · ${riskLabels[risk.state] || risk.state}`;
    const threshold = document.createElement("p");
    threshold.className = "risk-threshold";
    threshold.textContent = `关注 ${risk.threshold.watch} · 预警 ${risk.threshold.warning} · 保护 ${risk.threshold.protection}`;
    const evidence = document.createElement("small");
    evidence.textContent = risk.evidence?.join(" · ") || "等待有效信号";
    card.append(heading, value, threshold, evidence);
    if (risk.injected_signal) {
      const injected = document.createElement("p");
      injected.className = "risk-threshold";
      injected.textContent = `模拟注入 ${risk.injected_signal.value.toFixed(3)} · ${riskLabels[risk.injected_signal.state]}`;
      card.append(injected);
    }
    return card;
  }));
}

function createMastView(data) {
  const bounds = data.boundary.map(([, z]) => z);
  const coilRings = data.poloidalCoils.map(({ r, z }) => [r, z]);
  return {
    drawOrbit: (canvas, view, slice, settings, showCut, showCoils) =>
      drawAxisymmetricOrbit(canvas, data, view, slice, settings, showCut, showCoils ? coilRings : []),
    drawSection: (canvas, slice, settings) => drawSection(canvas, data, slice, settings),
    angle: 135,
    cutByDefault: true,
    heightLimit: 1.09,
    overlayLabel: "极向场线圈",
    orbitLabel: "绕对称轴旋转生成的托卡马克磁面三维视图",
    xPoints: true,
    poloidalNote: "环向角改变三维切面位置。MAST 平衡算例为轴对称，各环向位置的 R–Z 剖面相同。",
    horizontalNote: "调节高度可看到截面环宽变化。三维剖切保留切面以下的部分。",
    fluxLabel: "归一化极向磁通",
    sourceLabel: "FreeGS MAST 算例",
    parameters: [
      ["等离子体电流 Iₚ", `${data.plasmaCurrentMA.toFixed(2)} MA`],
      ["磁轴环向磁场 Bₜ", `${data.axisToroidalFieldT.toFixed(2)} T`],
      ["磁轴半径 R", `${data.axis[0].toFixed(3)} m`],
      ["最后闭合磁面高度", `${(Math.max(...bounds) - Math.min(...bounds)).toFixed(2)} m`],
    ],
  };
}

const deviceViews = { mast: createMastView, w7x: createStellaratorView, solovev: createFrcView };

export function mountDevice(data, initial, controls) {
  const model = deviceViews[initial.device.model](data);
  const view = { ...initialView };
  element("slice-angle").value = model.angle;
  element("slice-height").min = -model.heightLimit;
  element("slice-height").max = model.heightLimit;
  element("flux-label").textContent = model.fluxLabel;
  element("equilibrium-source").href = data.source;
  element("equilibrium-source").textContent = model.sourceLabel;
  if (data.scaleSource) {
    element("equilibrium-scale-source").href = data.scaleSource;
    element("equilibrium-scale-source").textContent = model.scaleSourceLabel;
    element("equilibrium-scale-source").hidden = false;
  }
  const poloidalLabel = model.poloidalLabel ?? "R–Z 剖面";
  const horizontalLabel = model.horizontalLabel ?? "X–Y 水平剖面";
  if (model.poloidalLabel) element("poloidal-option").textContent = poloidalLabel;
  if (model.horizontalLabel) element("horizontal-option").textContent = horizontalLabel;
  if (model.boundaryLabel) element("boundary-label").textContent = model.boundaryLabel;
  if (model.axisLabel) element("axis-label").textContent = model.axisLabel;
  orbit.setAttribute("aria-label", model.orbitLabel);
  cutaway.setAttribute("aria-pressed", String(model.cutByDefault));
  overlay.textContent = model.overlayLabel;
  element("model-assumptions").hidden = false;
  document.getElementById("geometry-views").hidden = false;
  element("operating-panel").hidden = false;
  element("setpoint-note").hidden = !initial.pulse;
  if (initial.pulse) element("fuel-title").textContent = "设定燃料";
  const renderPulse = initial.pulse ? mountPulse(controls.command) : null;
  const renderOperations = mountOperations(initial);

  const slice = { horizontal: false, angle: model.angle, height: 0, layer: "te" };
  let settings = initial.inputs;
  let pulse = initial.pulse;
  let actual = initial.actual_inputs ?? settings;
  const layerSelect = element("layer");
  let preferredLayer = layerSelect.value;
  let queued = false;
  let sectionDirty = true;
  function refresh(sectionChanged = false) {
    sectionDirty ||= sectionChanged;
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      if (sectionDirty) {
        model.drawSection(section, slice, actual);
        sectionDirty = false;
      }
      const showCut = cutaway.getAttribute("aria-pressed") === "true";
      const showOverlay = overlay.getAttribute("aria-pressed") === "true";
      model.drawOrbit(orbit, view, slice, actual, showCut, showOverlay);
    });
  }

  function updateProfileReadout() {
    const readout = element("profile-readout");
    readout.hidden = !pulse || slice.layer === "geometry";
    if (readout.hidden) return;
    const layer = layers[slice.layer];
    if (!layer.pulseDomain) {
      readout.textContent = "电子热扩散系数采用静态示例剖面。";
      return;
    }
    const value = layer.at(0, actual);
    const [ , upper] = slice.colorDomain ?? layer.domain(actual);
    const scale = slice.colorDomain ? " · 本脉冲固定色标" : "";
    const saturation = value > upper ? "（磁轴值超出色标）" : "";
    readout.textContent = `第 ${pulse.elapsed_seconds.toFixed(1)} 演示秒 · 磁轴 ${formatInput(value)} ${layer.unit}${scale}${saturation}`;
  }

  function updateSlice() {
    slice.horizontal = element("slice-type").value === "horizontal";
    slice.angle = Number(element("slice-angle").value);
    slice.height = Number(element("slice-height").value);
    const showingPlasma = actual.te !== null;
    slice.layer = showingPlasma ? preferredLayer : "geometry";
    layerSelect.value = slice.layer;
    layerSelect.disabled = !showingPlasma;
    element("angle-control").hidden = slice.horizontal;
    element("height-control").hidden = !slice.horizontal;
    element("angle-value").value = `${slice.angle}°`;
    element("height-value").value = `${slice.height.toFixed(2)} m`;
    element("section-title").textContent = slice.horizontal ? horizontalLabel : poloidalLabel;
    element("slice-note").textContent = slice.horizontal ? model.horizontalNote : model.poloidalNote;
    const layerName = showingPlasma ? layerSelect.selectedOptions[0].textContent : "磁面几何，无等离子体";
    section.setAttribute("aria-label", `${element("section-title").textContent}，${layerName}`);
    for (const item of document.querySelectorAll("[data-poloidal]")) item.hidden = slice.horizontal;
    element("x-point-key").hidden = slice.horizontal || !model.xPoints;
    const layer = layers[slice.layer];
    slice.colorDomain = pulse?.profile_reference && layer?.pulseDomain?.(pulse.profile_reference);
    element("color-key").hidden = !layer;
    if (layer) {
      const [minimum, maximum] = slice.colorDomain || layer.domain(actual);
      element("layer-caption").textContent = `${layer.label}（${layer.unit}）`;
      element("layer-min").textContent = Number(minimum.toFixed(2));
      element("layer-max").textContent = Number(maximum.toFixed(2));
    }
    updateProfileReadout();
    refresh(true);
  }

  const editing = new Set();
  let previouslyRendered = false;
  function renderState(state) {
    settings = state.inputs;
    const demoLink = element("system-demo-device");
    demoLink.hidden = !state.demo;
    if (state.demo) {
      element("system-demo-device-state").textContent = state.held || state.demo.fault ? "全系统演示 · 装置已进入保护或暂停。"
        : state.demo.cycle ? `全系统演示 · 第 ${state.demo.cycle} 次脉冲。` : "全系统演示 · 稳态运行。";
    }
    const nextActual = state.actual_inputs ?? settings;
    const redraw = !previouslyRendered || Object.keys(nextActual).some(key => actual[key] !== nextActual[key]);
    pulse = state.pulse;
    actual = nextActual;
    element("fuel").value = settings.fuel;
    element("fuel").disabled = ["ramp_up", "flat_top", "ramp_down"].includes(state.pulse?.phase);
    for (const [id, unit] of Object.entries(inputUnits)) {
      if (editing.has(id)) continue;
      element(id).value = settings[id];
      element(`${id}-value`).value = `${formatInput(settings[id])} ${unit}`;
    }
    element("state-version").textContent = `${state.pulse ? "状态版本" : "参数版本"} ${state.revision}`;
    updateParameters(data, model, settings, state.outputs, state.pulse);
    updateRisks(state);
    renderOperations(state);
    renderPulse?.(state);
    if (redraw) updateSlice();
    else updateProfileReadout();
    previouslyRendered = true;
  }
  for (const id of ["slice-type", "slice-angle", "slice-height"]) {
    element(id).addEventListener("input", updateSlice);
  }
  layerSelect.addEventListener("input", () => {
    preferredLayer = layerSelect.value;
    updateSlice();
  });
  element("fuel").addEventListener("change", event => controls.update({ fuel: event.target.value }));
  for (const [id, unit] of Object.entries(inputUnits)) {
    element(id).addEventListener("input", event => {
      editing.add(id);
      element(`${id}-value`).value = `${formatInput(event.target.valueAsNumber)} ${unit}`;
    });
    element(id).addEventListener("change", event => {
      editing.delete(id);
      controls.update({ [id]: Number(event.target.valueAsNumber.toFixed(2)) });
    });
    element(id).addEventListener("pointercancel", () => {
      editing.delete(id);
      element(id).value = settings[id];
      element(`${id}-value`).value = `${formatInput(settings[id])} ${unit}`;
    });
  }
  renderState(initial);

  for (const button of [cutaway, overlay]) {
    button.addEventListener("click", () => {
      button.setAttribute("aria-pressed", String(button.getAttribute("aria-pressed") !== "true"));
      refresh();
    });
  }
  document.getElementById("reset-view").addEventListener("click", () => {
    Object.assign(view, initialView);
    refresh();
  });

  let pointer;
  orbit.addEventListener("pointerdown", event => {
    if (!event.isPrimary || event.button !== 0) return;
    orbit.setPointerCapture(event.pointerId);
    pointer = [event.clientX, event.clientY];
  });
  orbit.addEventListener("pointermove", event => {
    if (!pointer || !orbit.hasPointerCapture(event.pointerId)) return;
    view.yaw += (event.clientX - pointer[0]) * 0.011;
    view.pitch += (event.clientY - pointer[1]) * 0.011;
    pointer = [event.clientX, event.clientY];
    constrainView(view);
    refresh();
  });
  orbit.addEventListener("lostpointercapture", () => { pointer = undefined; });
  orbit.addEventListener("wheel", event => {
    event.preventDefault();
    view.zoom *= Math.exp(-Math.sign(event.deltaY) * 0.12);
    constrainView(view);
    refresh();
  }, { passive: false });
  const keys = {
    ArrowLeft: () => { view.yaw -= 0.13; },
    ArrowRight: () => { view.yaw += 0.13; },
    ArrowUp: () => { view.pitch -= 0.13; },
    ArrowDown: () => { view.pitch += 0.13; },
    "+": () => { view.zoom *= 1.12; },
    "=": () => { view.zoom *= 1.12; },
    "-": () => { view.zoom /= 1.12; },
  };
  orbit.addEventListener("keydown", event => {
    if (!Object.hasOwn(keys, event.key)) return;
    event.preventDefault();
    keys[event.key]();
    constrainView(view);
    refresh();
  });

  const resize = new ResizeObserver(() => refresh(true));
  resize.observe(orbit);
  resize.observe(section);
  return renderState;
}
