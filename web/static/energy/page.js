const STATION_DEVICES = { "station-01": ["tokamak-01"], "station-02": ["tokamak-02"], "station-03": ["stellarator-01"], "station-04": ["frc-01"] };
const EVENT_LABELS = { device_trip: "装置跳机", storage_fault: "储能故障", line_limit: "线路受限", load_surge: "城市负荷突增", fuel_interrupt: "燃料供应中断" };
const LEVEL_LABELS = ["正常", "一级告警", "二级紧急"];
const PHASE_LABELS = {
  flat_top: "平顶",
  ramp_up: "爬升",
  ramp_down: "下降",
  cooldown: "冷却",
  complete: "结束",
  idle: "待机",
};
const HISTORY_SECONDS = 90;
let lastPayload = null;
const history = [];
const dischargeHistory = [];
const socHistory = [];
const freqHistory = [];
const injected = new Map();
const KIND_NOTES = {
  device_trip: "切断该站指定装置的出力，净出力直接归零；幅值滑杆对本事件无效。",
  storage_fault: "该站储能退出运行，缺口只能靠网架受入兜底；幅值滑杆对本事件无效。",
  line_limit: "该站净出力按幅值折减（净出力 = 原值 × (1 − 幅值)），幅值越大限制越重。",
  load_surge: "该站城市负荷按幅值抬升（负荷 = 原值 × (1 + 幅值)），幅值越大越难兜住。",
  fuel_interrupt: "该站装置出力只保留 20%（固定折减，幅值滑杆无效）。",
};
const MAGNITUDE_KINDS = new Set(["line_limit", "load_surge"]);
const LEFT_STEPS = [0.4, 0.8, 1.2, 1.6, 2.4, 3.2, 4, 8];
const RIGHT_STEPS = [0.2, 0.4, 0.8, 1.2, 1.6, 2.4, 3.2, 4, 8];
const PRESET_MAX_MW = 4.0;
const ACTION_LABELS = { shed_load: "切负荷 30%", storage_max_discharge: "储能满放", notify_supervisor: "升级通知", alert: "上报主管" };
let axisScale = { left: 0.4, right: 0.2 };
let axisNotice = null;
let socCanvasSize = { w: 0, h: 0, ratio: 0 };
let freqCanvasSize = { w: 0, h: 0, ratio: 0 };
const eventLog = [];
let stationCache = [];
let lastStations = [];
let networkLevel = 0;
let sortDir = 0;          /* 0 不排序 / 1 缺口降序 / -1 升序 */
let onlyAlarm = false;
let stationCount = 6;     /* 5–6 站切换：只影响页面展示的站点集合，不改变全网计算 */
let soundOn = false;
let chartFrame = 0;
let canvasSize = { w: 0, h: 0, ratio: 0 };

async function request(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(detail.detail || `请求失败（${response.status}）`);
  }
  return response.json();
}
const $ = (id) => document.getElementById(id);
const safeNumber = (value) => Math.abs(Number(value) || 0) < 0.005 ? 0 : Number(value) || 0;
const fixed = (value) => safeNumber(value).toFixed(2);

function setupStations(stations) {
  if (stationCache.length) return;
  stationCache = stations;
  const select = $("inject-station");
  stations.forEach((station) => {
    const option = document.createElement("option");
    option.value = station.id;
    option.textContent = `${station.city} · ${station.name}`;
    select.append(option);
  });
  /* 默认选成都：它的自身负荷（3.5 MW）远大于上级电网兜底能力，跳机后才会真的出缺口 */
  if (stations.some((station) => station.id === "station-03")) select.value = "station-03";
  updateDevices();
  const feedback = $("inject-feedback");
  if (!feedback.textContent) {
    feedback.className = "feedback hint";
    feedback.textContent = "提示：装置跳机只切断该站自身出力，缺口先由上级电网（0.60 MW）兜底；想看到告警请选成都（station-03）。";
  }
}

function updateDevices() {
  const kind = $("inject-kind").value;
  const station = $("inject-station").value;
  const select = $("inject-device");
  const devices = STATION_DEVICES[station] || [];
  select.replaceChildren();
  devices.forEach((device) => {
    const option = document.createElement("option");
    option.value = device;
    option.textContent = device;
    select.append(option);
  });
  const unavailable = kind === "device_trip" && !devices.length;
  select.disabled = kind !== "device_trip" || !devices.length;
  const magnitude = $("inject-magnitude");
  magnitude.disabled = !MAGNITUDE_KINDS.has(kind);
  $("inject-magnitude-value").textContent = magnitude.disabled ? "不适用" : Number(magnitude.value).toFixed(2);
  $("inject-kind-note").textContent = KIND_NOTES[kind] || "";
  $("inject-submit").disabled = !station || unavailable;
  if (unavailable) $("inject-feedback").textContent = "该站暂无装置，不能注入装置跳机";
  else if ($("inject-feedback").textContent.includes("暂无装置")) $("inject-feedback").textContent = "";
}

function renderStatus(totals) {
  const level = Math.max(0, Math.min(2, Number(totals.max_level) || 0));
  const badge = $("max-level");
  badge.textContent = LEVEL_LABELS[level];
  badge.className = `tone-${level}`;
  const tile = $("tile-level");
  tile.className = `tile level-${level}`;
  $("alarm-edge").dataset.level = String(level);
  $("total-shortfall").textContent = fixed(totals.shortfall_mw);
  $("total-demand").textContent = fixed(totals.demand_mw);
  $("active-count").textContent = String(totals.active_event_count || 0);
  const delivered = safeNumber(totals.delivered_mw);
  $("total-delivered").textContent = fixed(delivered);
  $("tile-delivered").className = delivered > 0.005 ? "tile level-1" : "tile level-0";
}

/* —— 频率：单独一块指标与一条带图，不复用缺口量程 —— */
function renderFrequency(freq) {
  if (!freq) return;
  const hz = Number(freq.hz) || 50;
  const level = Math.max(0, Math.min(2, Number(freq.level) || 0));
  const value = $("frequency-hz");
  value.textContent = hz.toFixed(3);
  value.className = `tone-${level}`;
  $("tile-frequency").className = `tile level-${level}`;
  const rocof = Number(freq.rocof_hz_s) || 0;
  $("frequency-note").textContent = `RoCoF ${rocof >= 0 ? "+" : ""}${rocof.toFixed(3)} Hz/s · 惯量 ${(Number(freq.inertia_h) || 0).toFixed(1)} s`;
  const cap = $("freq-inertia");
  if (cap) cap.textContent = `惯量 ${(Number(freq.inertia_h) || 0).toFixed(1)} s · 基准 ${(Number(freq.base_mva) || 60).toFixed(0)} MVA`;
}

function renderStations(stations) {
  const rows = $("station-rows");
  stations.forEach((station) => {
    let row = rows.querySelector(`[data-station="${station.id}"]`);
    if (!row) {
      row = document.createElement("tr");
      row.dataset.station = station.id;
      row.innerHTML = `<td data-col="name"></td><td data-col="net"></td><td data-col="import"></td><td data-col="demand"></td><td data-col="shortfall"></td><td data-col="storage"></td><td data-col="soc"></td><td data-col="events"></td><td data-col="advice"></td>`;
      row.classList.add("clickable");
      row.title = "点击跳到电网拓扑并定位该站";
      row.addEventListener("click", () => {
        location.href = `/network?focus=${row.dataset.station}`;
      });
      rows.append(row);
    }
    const level = Math.max(0, Math.min(2, Number(station.level) || 0));
    row.className = level ? `level-row-${level}` : "";
    const name = row.querySelector('[data-col="name"]');
    const dot = document.createElement("span");
    dot.className = `dot level-${level}`;
    dot.title = LEVEL_LABELS[level];
    const tag = document.createElement("small");
    tag.className = "station-tag";
    tag.textContent = STATION_DEVICES[station.id] ? "含装置" : "仅受电";
    name.replaceChildren(dot, document.createTextNode(station.city), tag);
    const hasDevice = Boolean(STATION_DEVICES[station.id]);
    const netCell = row.querySelector('[data-col="net"]');
    if (hasDevice) {
      const aux = safeNumber(station.aux_mw);
      netCell.textContent = "";
      netCell.append(document.createTextNode(fixed(station.net_mw)));
      if (aux > 0.005) {
        const auxTag = document.createElement("small");
        auxTag.className = "aux-tag";
        auxTag.textContent = `厂用 ${fixed(aux)}`;
        netCell.append(auxTag);
      }
      const phaseLabel = PHASE_LABELS[station.phase];
      /* 三个数都用显示值反算，保证“毛电 = 厂用 + 输配 + 上网”在提示里能对上账 */
      const grossShown = Number(fixed(station.gross_mw));
      const netShown = Number(fixed(station.net_mw));
      const auxShown = Number(fixed(aux));
      const lossShown = Math.max(grossShown - auxShown - netShown, 0);
      netCell.title = `毛电 ${fixed(station.gross_mw)} MW = 厂用 ${fixed(aux)} MW`
        + ` + 输配损耗 ${fixed(lossShown)} MW + 上网 ${fixed(station.net_mw)} MW`
        + ` · 并网系数 ${fixed(station.net_fraction)}`
        + (phaseLabel ? ` · 装置阶段 ${phaseLabel}` : "");
    } else {
      netCell.textContent = "—";
      netCell.title = "";
    }
    const importCell = row.querySelector('[data-col="import"]');
    importCell.textContent = fixed(station.import_mw);
    importCell.style.color = Number(fixed(station.import_mw)) > 0.005 ? "var(--muted)" : "";
    row.querySelector('[data-col="demand"]').textContent = fixed(station.demand_mw);
    const shortfall = fixed(station.shortfall_mw);
    const cell = row.querySelector('[data-col="shortfall"]');
    cell.textContent = shortfall;
    cell.style.color = Number(shortfall) > 0.005 ? "var(--amber)" : "";
    const storageCell = row.querySelector('[data-col="storage"]');
    const delivered = safeNumber(station.delivered_mw);
    const faulted = Array.isArray(station.active_events) && station.active_events.includes("storage_fault");
    if (faulted) {
      storageCell.textContent = "退出运行";
      storageCell.style.color = "var(--muted)";
      storageCell.title = "储能故障：该站储能在事件期间不参与调峰";
    } else if (delivered > 0.005) {
      storageCell.textContent = `↓ ${fixed(delivered)}`;
      storageCell.style.color = "var(--red)";
      storageCell.title = station.exhausted ? "储能已耗尽，正在用最后一点能量" : "储能正在放电支撑缺口";
    } else if (station.exhausted) {
      storageCell.textContent = "已耗尽";
      storageCell.style.color = "var(--red)";
      storageCell.title = "储能触底，等缺口消失后按额定功率的一半回充";
    } else if (safeNumber(station.soc) < 0.999) {
      storageCell.textContent = "回充";
      storageCell.style.color = "var(--cyan)";
      storageCell.title = "按额定功率的一半、0.93 效率回充（演示口径）";
    } else {
      storageCell.textContent = "—";
      storageCell.style.color = "";
      storageCell.title = "储能满电待机";
    }
    const soc = safeNumber(station.soc);
    const socCell = row.querySelector('[data-col="soc"]');
    const storageDown = (station.active_events || []).includes("storage_fault");
    if (storageDown) {
      socCell.textContent = "退出运行";
      socCell.style.color = "var(--red)";
      socCell.title = "储能故障：该站储能在事件期间退出运行";
    } else {
      const socMode = delivered > 0.005 ? "↓ 放电" : (station.exhausted ? "已耗尽" : (soc < 0.999 ? "↑ 回充" : "满电"));
      socCell.innerHTML = `${(soc * 100).toFixed(0)}%<span class="soc-tag">${socMode}</span>`
        + (Number(station.shed_ratio) > 0 ? `<span class="shed-tag">已自动切负荷 ${Math.round(Number(station.shed_ratio) * 100)}%</span>` : "");
      socCell.style.color = soc <= 0.15 ? "var(--red)" : soc < 0.5 ? "var(--amber)" : "";
    }
    row.querySelector('[data-col="events"]').textContent = station.active_events?.map((kind) => EVENT_LABELS[kind] || kind).join("，") || "—";
    const adviceCell = row.querySelector('[data-col="advice"]');
    const actions = Array.isArray(station.actions) ? station.actions : [];
    if (actions.length) {
      const first = ACTION_LABELS[actions[0].action] || actions[0].action;
      adviceCell.textContent = actions.length > 1 ? `${first} +${actions.length - 1}` : first;
      adviceCell.style.color = "var(--amber)";
      adviceCell.title = actions.map((item) => item.note).join("\n");
    } else {
      adviceCell.textContent = "—";
      adviceCell.style.color = "";
      adviceCell.title = "";
    }
    row.classList.toggle("is-alarm", level > 0);
  });

  /* 排序 + 过滤：只改显示顺序与可见性，不改数据 */
  const visible = stations.filter((station) => !onlyAlarm || (Number(station.level) || 0) > 0);
  if (sortDir) {
    visible.sort((a, b) => {
      const diff = (Number(b.shortfall_mw) || 0) - (Number(a.shortfall_mw) || 0);
      return sortDir > 0 ? diff : -diff;
    });
  }
  [...rows.children].forEach((row) => { row.hidden = true; });
  visible.forEach((station) => {
    const row = rows.querySelector(`[data-station="${station.id}"]`);
    if (row) { row.hidden = false; rows.append(row); }
  });
}

/* —— 曲线：深色网格 + 面积填充 —— */
function drawChart() {
  const canvas = $("shortfall-chart");
  const rect = canvas.getBoundingClientRect();
  const ratio = window.devicePixelRatio || 1;
  const width = Math.max(260, rect.width);
  const height = Math.max(180, rect.height);
  if (canvasSize.w !== width || canvasSize.h !== height || canvasSize.ratio !== ratio) {
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    canvasSize = { w: width, h: height, ratio };
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, width, height);

  const padL = 44, padR = 46, padT = 56, padB = 24;
  const plotW = width - padL - padR, plotH = height - padT - padB;
  const peak = history.reduce((best, value) => Math.max(best, value), 0);
  const dischargePeak = dischargeHistory.reduce((best, value) => Math.max(best, value), 0);
  /* 量程跟着功率自己走：涨了立刻抬档，回落要跌到当前量程的 45% 以下才缩，避免来回跳 */
  const chooseScale = (value, current, steps) => {
    const need = Math.max(value * 1.12, steps[0]);
    if (need > current) return steps.find((step) => step >= need) || steps[steps.length - 1];
    if (need < current * 0.45) return steps.find((step) => step >= need) || steps[0];
    return current;
  };
  const nextScale = {
    left: chooseScale(peak, axisScale.left, LEFT_STEPS),
    right: chooseScale(dischargePeak, axisScale.right, RIGHT_STEPS),
  };
  if (nextScale.left !== axisScale.left || nextScale.right !== axisScale.right) {
    const prev = axisScale;
    axisScale = nextScale;
    const changed = nextScale.left !== prev.left
      ? `缺口量程 0–${nextScale.left.toFixed(1)} MW`
      : `放电量程 0–${nextScale.right.toFixed(1)} MW`;
    axisNotice = { text: `已自动切到最适合观看的量程 · ${changed}`, until: Date.now() + 3200 };
  }
  const max = axisScale.left;
  const dischargeMax = axisScale.right;

  ctx.strokeStyle = "rgba(127,227,207,.10)";
  ctx.lineWidth = 1;
  ctx.font = "11px ui-monospace, Consolas, monospace";
  ctx.fillStyle = "rgba(139,166,162,.7)";
  for (let i = 0; i <= 4; i += 1) {
    const y = padT + (plotH * i) / 4;
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(padL + plotW, y);
    ctx.stroke();
    const value = max * (1 - i / 4);
    ctx.fillText(value.toFixed(2), 6, y + 4);
  }
  /* 右轴：储能放电功率，只标顶/底两档，避免和左轴刻度挤在一起 */
  ctx.textAlign = "right";
  ctx.fillStyle = "rgba(240,180,97,.62)";
  ctx.fillText(dischargeMax.toFixed(2), padL + plotW + padR - 10, padT + 4);
  ctx.fillText("0.00", padL + plotW + padR - 10, padT + plotH + 4);
  ctx.textAlign = "left";
  ctx.fillStyle = "rgba(139,166,162,.7)";
  ctx.fillText("缺口 MW", 6, padT - 18);
  ctx.textAlign = "right";
  ctx.fillStyle = "rgba(240,180,97,.62)";
  ctx.fillText("放电 MW", padL + plotW + padR - 10, padT - 18);
  ctx.fillStyle = "rgba(139,166,162,.7)";
  ctx.fillText("−90 s", padL, height - 8);
  ctx.textAlign = "right";
  ctx.fillText("现在", padL + plotW, height - 8);
  /* 纵向时间刻度：横轴是“多久以前”，所以越靠左越早 */
  ctx.strokeStyle = "rgba(127,227,207,.07)";
  ctx.textAlign = "center";
  for (let s = 30; s < HISTORY_SECONDS; s += 30) {
    const x = padL + plotW * (1 - s / HISTORY_SECONDS);
    ctx.beginPath();
    ctx.moveTo(x, padT);
    ctx.lineTo(x, padT + plotH);
    ctx.stroke();
    ctx.fillStyle = "rgba(139,166,162,.45)";
    ctx.fillText(`−${s} s`, x, height - 8);
  }
  ctx.textAlign = "left";

  /* 量程切换提示：画在图内，切换后停留约 3 秒，够观众看见 */
  updateChartNote();
  if (axisNotice && Date.now() < axisNotice.until) {
    ctx.font = "12px ui-monospace, Consolas, monospace";
    const text = axisNotice.text;
    const textW = ctx.measureText(text).width;
    const boxW = Math.min(plotW, textW + 20);
    const boxX = padL + (plotW - boxW) / 2;
    const boxY = padT + 6;
    ctx.fillStyle = "rgba(6,19,26,.94)";
    ctx.fillRect(boxX, boxY, boxW, 24);
    ctx.strokeStyle = "rgba(127,227,207,.55)";
    ctx.lineWidth = 1;
    ctx.strokeRect(boxX + .5, boxY + .5, boxW - 1, 23);
    ctx.fillStyle = "#7fe3cf";
    ctx.textAlign = "center";
    ctx.fillText(text, padL + plotW / 2, boxY + 16, boxW - 12);
    ctx.textAlign = "left";
  }

  if (!history.length) return;

  /* 顶部摘要：即使没有告警也给出可读事实，避免一整块空图 */
  const exceedRuns = history.reduce((count, value, index) => {
    const prev = index ? history[index - 1] : 0;
    return count + (value > 0.005 && prev <= 0.005 ? 1 : 0);
  }, 0);
  ctx.fillStyle = "rgba(232,246,242,.78)";
  const overflow = peak > max + 0.001 ? " · 峰值超出量程" : "";
  ctx.fillText(`峰值 ${peak.toFixed(2)} MW · 越限 ${exceedRuns} 次 · 储能放电峰值 ${dischargePeak.toFixed(2)} MW${overflow}`, padL, 14);

  const slots = HISTORY_SECONDS * 2;                       /* 每 500 ms 一个采样点 */
  const xAt = (index) => padL + plotW * (1 - (history.length - 1 - index) / (slots - 1));
  const yAt = (value) => padT + plotH * (1 - Math.min(value, max) / max);
  const yAtD = (value) => padT + plotH * (1 - Math.min(value, dischargeMax) / dischargeMax);

  const gradient = ctx.createLinearGradient(0, padT, 0, padT + plotH);
  gradient.addColorStop(0, "rgba(127,227,207,.30)");
  gradient.addColorStop(1, "rgba(127,227,207,.02)");
  ctx.beginPath();
  ctx.moveTo(xAt(0), padT + plotH);
  history.forEach((value, index) => ctx.lineTo(xAt(index), yAt(value)));
  ctx.lineTo(xAt(history.length - 1), padT + plotH);
  ctx.closePath();
  ctx.fillStyle = gradient;
  ctx.fill();

  /* 储能放电：虚线 + 右轴刻度，未被顶到 0 时也照实画出来 */
  if (dischargeHistory.length) {
    ctx.beginPath();
    dischargeHistory.forEach((value, index) => {
      const x = xAt(index), y = yAtD(value);
      index ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
    });
    ctx.setLineDash([5, 4]);
    ctx.lineWidth = 1.6;
    ctx.strokeStyle = "rgba(240,180,97,.9)";
    ctx.shadowColor = "rgba(240,180,97,.32)";
    ctx.shadowBlur = 6;
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.shadowBlur = 0;
  }

  const alarmed = history.length ? history[history.length - 1] > 0.005 : false;
  ctx.beginPath();
  history.forEach((value, index) => {
    const x = xAt(index), y = yAt(value);
    index ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
  });
  ctx.lineWidth = 2;
  ctx.strokeStyle = alarmed ? "#f0b461" : "#7fe3cf";
  ctx.shadowColor = alarmed ? "rgba(240,180,97,.55)" : "rgba(127,227,207,.55)";
  ctx.shadowBlur = 8;
  ctx.stroke();
  ctx.shadowBlur = 0;

  const [lastX, lastY] = [xAt(history.length - 1), yAt(history[history.length - 1])];
  ctx.beginPath();
  ctx.arc(lastX, lastY, 2.6, 0, Math.PI * 2);
  ctx.fillStyle = alarmed ? "#f0b461" : "#7fe3cf";
  ctx.fill();

  if (peak <= 0.005 && dischargePeak <= 0.005) {
    ctx.fillStyle = "rgba(139,166,162,.72)";
    ctx.textAlign = "center";
    ctx.fillText("近 90 秒无缺口，储能待机", padL + plotW / 2, padT + plotH / 2);
    ctx.textAlign = "left";
  }
}

function updateChartNote() {
  const note = $("chart-note");
  const now = Date.now();
  const over = axisScale.left > PRESET_MAX_MW + 0.001;
  const cap = over ? " · 已超出预设上限，临时扩展至 8 MW" : "";
  const peakGap = Math.max(0, ...history);
  const peakDischarge = Math.max(0, ...dischargeHistory);
  const coverage = peakGap > 0.01
    ? ` · 储能覆盖率 ${Math.min(100, Math.round(peakDischarge / peakGap * 100))}%（左轴缺口 / 右轴放电）`
    : " · 左轴缺口 / 右轴储能放电";
  if (axisNotice && now < axisNotice.until) {
    note.textContent = `已自动切换量程 · 0–${axisScale.left.toFixed(1)} MW${cap}${coverage}`;
    note.classList.add("is-fresh");
  } else {
    note.textContent = `每 500 ms 更新 · 量程 0–${axisScale.left.toFixed(1)} MW${cap}${coverage}`;
    note.classList.remove("is-fresh");
  }
}

/* —— SOC 带图：放电按能量扣减，回充按额定功率的一半 —— */
function drawSocChart() {
  const canvas = $("soc-chart");
  if (!canvas) return;
  const rect = canvas.getBoundingClientRect();
  const ratio = window.devicePixelRatio || 1;
  const width = Math.max(260, rect.width);
  const height = Math.max(56, rect.height);
  if (socCanvasSize.w !== width || socCanvasSize.h !== height || socCanvasSize.ratio !== ratio) {
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    socCanvasSize = { w: width, h: height, ratio };
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, width, height);

  const padL = 44, padR = 46, padT = 8, padB = 14;
  const plotW = width - padL - padR, plotH = height - padT - padB;
  if (plotH <= 4) return;

  ctx.font = "10px ui-monospace, Consolas, monospace";
  [1, 0.5, 0].forEach((value, index) => {
    const y = padT + plotH * index / 2;
    ctx.strokeStyle = "rgba(127,227,207,.09)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(padL + plotW, y);
    ctx.stroke();
    ctx.fillStyle = "rgba(139,166,162,.6)";
    ctx.fillText(`${(value * 100).toFixed(0)}%`, 8, y + 3);
  });
  if (!socHistory.length) return;

  const slots = HISTORY_SECONDS * 2;
  const xAt = (index) => padL + plotW * (1 - (socHistory.length - 1 - index) / (slots - 1));
  const yAt = (value) => padT + plotH * (1 - value);

  const gradient = ctx.createLinearGradient(0, padT, 0, padT + plotH);
  gradient.addColorStop(0, "rgba(127,227,207,.20)");
  gradient.addColorStop(1, "rgba(127,227,207,.02)");
  ctx.beginPath();
  ctx.moveTo(xAt(0), padT + plotH);
  socHistory.forEach((value, index) => ctx.lineTo(xAt(index), yAt(value)));
  ctx.lineTo(xAt(socHistory.length - 1), padT + plotH);
  ctx.closePath();
  ctx.fillStyle = gradient;
  ctx.fill();

  const last = socHistory[socHistory.length - 1];
  const tone = last <= 0.15 ? "#f2705c" : last < 0.5 ? "#f0b461" : "#7fe3cf";
  ctx.beginPath();
  socHistory.forEach((value, index) => {
    const x = xAt(index), y = yAt(value);
    index ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
  });
  ctx.lineWidth = 1.8;
  ctx.strokeStyle = tone;
  ctx.shadowColor = tone;
  ctx.shadowBlur = 6;
  ctx.stroke();
  ctx.shadowBlur = 0;

  ctx.beginPath();
  ctx.arc(xAt(socHistory.length - 1), yAt(last), 2.2, 0, Math.PI * 2);
  ctx.fillStyle = tone;
  ctx.fill();
}

/* —— 频率带图：纵轴固定 48.9–50.5 Hz，标出额定线与两级阈值 —— */
function drawFreqChart() {
  const canvas = $("freq-chart");
  if (!canvas) return;
  const rect = canvas.getBoundingClientRect();
  const ratio = window.devicePixelRatio || 1;
  const width = Math.max(260, rect.width);
  const height = Math.max(48, rect.height);
  if (freqCanvasSize.w !== width || freqCanvasSize.h !== height || freqCanvasSize.ratio !== ratio) {
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    freqCanvasSize = { w: width, h: height, ratio };
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, width, height);

  const padL = 44, padR = 46, padT = 8, padB = 14;
  const plotW = width - padL - padR, plotH = height - padT - padB;
  if (plotH <= 4) return;
  const MIN_HZ = 47.5, MAX_HZ = 50.5;
  const yAt = (hz) => padT + plotH * (1 - (Math.max(MIN_HZ, Math.min(MAX_HZ, hz)) - MIN_HZ) / (MAX_HZ - MIN_HZ));

  ctx.font = "10px ui-monospace, Consolas, monospace";
  [[50.5, "rgba(139,166,162,.55)", "50.5"], [50.0, "rgba(127,227,207,.30)", "50.0"],
   [49.5, "rgba(242,112,92,.32)", "49.5"], [48.5, "rgba(242,112,92,.16)", null],
   [47.5, "rgba(139,166,162,.45)", "47.5"]].forEach(([hz, color, label]) => {
    const y = yAt(hz);
    ctx.strokeStyle = color;
    ctx.setLineDash(hz === 50.0 ? [] : [3, 4]);
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(padL + plotW, y);
    ctx.stroke();
    ctx.setLineDash([]);
    if (label) {
      ctx.fillStyle = "rgba(139,166,162,.6)";
      ctx.fillText(label, 8, y + 3);
    }
  });
  if (!freqHistory.length) return;

  const slots = HISTORY_SECONDS * 2;
  const xAt = (index) => padL + plotW * (1 - (freqHistory.length - 1 - index) / (slots - 1));
  const gradient = ctx.createLinearGradient(0, padT, 0, padT + plotH);
  gradient.addColorStop(0, "rgba(127,227,207,.18)");
  gradient.addColorStop(1, "rgba(127,227,207,.02)");
  ctx.beginPath();
  ctx.moveTo(xAt(0), padT + plotH);
  freqHistory.forEach((value, index) => ctx.lineTo(xAt(index), yAt(value)));
  ctx.lineTo(xAt(freqHistory.length - 1), padT + plotH);
  ctx.closePath();
  ctx.fillStyle = gradient;
  ctx.fill();

  const last = freqHistory[freqHistory.length - 1];
  const tone = last <= 49.5 ? "#f2705c" : last <= 49.8 ? "#f0b461" : "#7fe3cf";
  ctx.beginPath();
  freqHistory.forEach((value, index) => {
    const x = xAt(index), y = yAt(value);
    index ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
  });
  ctx.lineWidth = 1.8;
  ctx.strokeStyle = tone;
  ctx.shadowColor = tone;
  ctx.shadowBlur = 6;
  ctx.stroke();
  ctx.shadowBlur = 0;
  ctx.beginPath();
  ctx.arc(xAt(freqHistory.length - 1), yAt(last), 2.2, 0, Math.PI * 2);
  ctx.fillStyle = tone;
  ctx.fill();

  const nadir = Math.min(...freqHistory);
  ctx.fillStyle = "rgba(232,246,242,.66)";
  ctx.textAlign = "right";
  ctx.fillText(`最低 ${nadir.toFixed(3)} Hz`, padL + plotW, padT + 10);
  ctx.textAlign = "left";
}
/* —— 储能档位：30 分钟演示档 / 2 小时工程档 —— */
function applyStorageLabel(profile) {
  const button = $("storage-toggle");
  if (!button || !profile) return;
  button.dataset.profile = profile.profile;
  button.textContent = profile.profile === "real2h" ? "储能 · 2 小时" : "储能 · 30 分钟";
  button.title = `当前档位：${profile.label}。点击切换（只改容量，不改 SOC 比例）。`;
}

$("storage-toggle").addEventListener("click", async () => {
  const button = $("storage-toggle");
  const next = button.dataset.profile === "real2h" ? "demo30" : "real2h";
  button.disabled = true;
  try {
    const result = await request("/api/network/storage-profile", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile: next }),
    });
    applyStorageLabel(result);
    logEvent(`储能档位切到 ${result.label}`, "event");
    await refresh();
    await refreshPlan();
  } catch (error) {
    logEvent(`切换储能档位失败：${error.message}`, "alarm");
  } finally {
    button.disabled = false;
  }
});

const resetDemoButton = $("reset-demo");
if (resetDemoButton) {
  resetDemoButton.addEventListener("click", async () => {
    resetDemoButton.disabled = true;
    try {
      const result = await request("/api/energy/reset-demo", { method: "POST" });
      lastSignalReport = null;
      lastSignalHtml = "";
      pendingProposal = null;
      renderedProposalId = null;
      $("signal-result").innerHTML = "暂无异常上报。";
      $("request-result").textContent = "暂无需求。提交后 Agent 将给出多个方案、推荐项与风险。";
      logEvent(result.message || "演示状态已归零", "event");
      await refresh();
      await refreshAgent();
      await refreshPlan();
    } catch (error) {
      logEvent(`演示归零失败：${error.message}`, "alarm");
    } finally {
      resetDemoButton.disabled = false;
    }
  });
}

/* —— 三段式方案：每 2 秒按运行态重算一次，不必跟 500 ms 一起刷 —— */
async function refreshPlan() {
  try {
    const payload = await request("/api/plan");
    $("plan-headline").textContent = payload.headline || "";
    payload.stages.forEach((stage) => {
      const list = document.querySelector(`.plan-stage[data-stage="${stage.key}"] ul`);
      if (!list) return;
      list.replaceChildren();
      stage.items.forEach((item) => {
        const li = document.createElement("li");
        li.className = `sev-${item.severity}`;
        li.textContent = item.text;
        li.title = `依据：${item.evidence}`;
        list.append(li);
      });
    });
    $("plan-note").textContent = "每 2 秒根据运行态重算";
  } catch (error) {
    $("plan-note").textContent = "方案读取失败，稍后重试";
  }
}

function scheduleChart() {
  drawChart();
  drawSocChart();
  drawFreqChart();
}

function logEvent(text, tone) {
  const time = new Date().toLocaleTimeString("zh-CN", { hour12: false });
  eventLog.unshift({ time, text, tone });
  while (eventLog.length > 8) eventLog.pop();
  renderHistory();
}

function renderHistory() {
  const list = $("event-history");
  list.replaceChildren();
  if (!eventLog.length) {
    const empty = document.createElement("li");
    empty.className = "empty-event";
    empty.textContent = "暂无记录";
    list.append(empty);
    return;
  }
  eventLog.forEach((entry) => {
    const li = document.createElement("li");
    li.className = `hist-${entry.tone}`;
    const time = document.createElement("time");
    time.textContent = entry.time;
    const text = document.createElement("span");
    text.textContent = entry.text;
    li.append(time, text);
    list.append(li);
  });
}

function trackLevels(stations) {
  let maxLevel = 0;
  let worst = null;
  stations.forEach((station) => {
    const level = Math.max(0, Math.min(2, Number(station.level) || 0));
    if (level > maxLevel) {
      maxLevel = level;
      worst = station;
    } else if (level > 0 && level === maxLevel
      && (!worst || safeNumber(station.shortfall_mw) > safeNumber(worst.shortfall_mw))) {
      worst = station;
    }
  });
  if (maxLevel === networkLevel) return;
  const rising = maxLevel > networkLevel;
  networkLevel = maxLevel;
  if (!maxLevel) {
    logEvent("全网恢复正常", "ok");
  } else if (rising) {
    logEvent(`${worst.city} → ${LEVEL_LABELS[maxLevel]}（缺口 ${fixed(worst.shortfall_mw)} MW）`, maxLevel === 2 ? "alarm" : "warn");
    if (maxLevel === 2) beepAlarm();
  } else {
    logEvent(`等级回落至 ${LEVEL_LABELS[maxLevel]}（最重 ${worst.city} 缺口 ${fixed(worst.shortfall_mw)} MW）`, "warn");
  }
}

function renderDrill(stations) {
  const bar = $("drill-bar");
  const now = Date.now();
  const items = [];
  stations.forEach((station) => (station.active_events || []).forEach((kind) => {
    const local = injected.get(`${kind}:${station.id}`);
    const remaining = local ? local.duration - (now - local.started) / 1000 : null;
    if (remaining !== null && remaining <= 0) return;
    items.push({ station, kind, remaining, duration: local ? local.duration : null });
  }));
  if (!items.length) {
    bar.hidden = true;
    return;
  }
  const item = items.sort((a, b) => (a.remaining ?? 1e9) - (b.remaining ?? 1e9))[0];
  const level = Math.max(1, Number(item.station.level) || 1);
  bar.hidden = false;
  bar.className = `drill-bar level-${level}`;
  bar.querySelector(".drill-label").textContent =
    `${EVENT_LABELS[item.kind] || item.kind} · ${item.station.city}${items.length > 1 ? `（共 ${items.length} 起）` : ""}`;
  const fillEl = bar.querySelector(".drill-track > i");
  const remainEl = bar.querySelector(".drill-remain");
  if (item.remaining === null || !item.duration) {
    fillEl.style.width = "100%";
    fillEl.classList.add("is-running");
    remainEl.textContent = "进行中";
  } else {
    fillEl.classList.remove("is-running");
    fillEl.style.width = `${Math.max(0, Math.min(100, (item.remaining / item.duration) * 100)).toFixed(1)}%`;
    remainEl.textContent = `剩余 ${item.remaining.toFixed(1)} 秒`;
  }
}

function renderEvents(stations) {
  const list = $("event-list");
  const now = Date.now();
  const active = [];
  stations.forEach((station) => (station.active_events || []).forEach((kind) => {
    const local = injected.get(`${kind}:${station.id}`);
    /* 事件可能是别的客户端 / curl 注入的，本地没有倒计时就按“进行中”处理 */
    const remaining = local ? local.duration - (now - local.started) / 1000 : null;
    if (remaining !== null && remaining <= 0) return;
    active.push({ station, kind, remaining });
  }));
  list.replaceChildren();
  if (!active.length) {
    const empty = document.createElement("li");
    empty.className = "empty-event";
    empty.textContent = "暂无活跃事件";
    list.append(empty);
    return;
  }
  active.forEach((item) => {
    const li = document.createElement("li");
    const suffix = item.remaining === null ? "进行中" : `剩余 ${Math.max(0, item.remaining).toFixed(1)} 秒`;
    li.textContent = `${EVENT_LABELS[item.kind] || item.kind} · ${item.station.city} · ${suffix}`;
    list.append(li);
  });
}

function updateIntegrationUI(payload, balance) {
  const chip = $("station-chip");
  if (chip) chip.textContent = `${stationCount} 站 · 4 装置`;
  const demoInfo = balance.demo || {};
  const demoChip = $("demo-chip");
  if (demoChip) {
    demoChip.textContent = demoInfo.active
      ? `系统演示 · 运行中 ${Math.round(Number(demoInfo.elapsed_seconds) || 0)} s`
      : "系统演示 · 未启动";
    demoChip.classList.toggle("is-live", Boolean(demoInfo.active));
  }
  const note = $("table-note");
  if (note) {
    const unassigned = payload.unassigned_devices || [];
    const suffix = stationCount < 6 ? `（指标按所选站重算，频率仍为全网）` : "";
    const totalStations = stationCache.length || 6;
    note.textContent = `${stationCount} / ${totalStations} 个电站${suffix} · MW`
      + (unassigned.length ? ` · 未挂接站点的装置 ${unassigned.map((item) => item.id).join("、")}` : "");
  }
  const rail = $("rail-stations");
  if (rail) rail.textContent = String(stationCount);
}

async function refresh() {
  if (document.hidden) return;
  try {
    const payload = await request(`/api/network?stations=${stationCount}`);
    lastPayload = payload;
    const balance = payload.balance;
    setupStations(balance.stations);
    const visibleIds = new Set((payload.network?.stations || []).map((item) => item.id));
    const stations = visibleIds.size ? balance.stations.filter((item) => visibleIds.has(item.id)) : balance.stations;
    const deliveredTotal = stations.reduce((sum, item) => sum + safeNumber(item.delivered_mw), 0);
    const totals = {
      ...balance.totals,
      shortfall_mw: stations.reduce((sum, item) => sum + safeNumber(item.shortfall_mw), 0),
      demand_mw: stations.reduce((sum, item) => sum + safeNumber(item.demand_mw), 0),
      net_mw: stations.reduce((sum, item) => sum + safeNumber(item.net_mw), 0),
      aux_mw: stations.reduce((sum, item) => sum + safeNumber(item.aux_mw), 0),
      max_level: Math.max(...stations.map((item) => Number(item.level) || 0), Number(balance.frequency?.level) || 0),
      station_count: stations.length,
      active_event_count: stations.reduce((sum, item) => sum + (item.active_events || []).length, 0),
      delivered_mw: deliveredTotal,
    };
    lastStations = stations;
    renderStatus(totals);
    renderFrequency(balance.frequency);
    if (balance.storage_profile) applyStorageLabel(balance.storage_profile);
    renderStations(stations);
    renderDrill(stations);
    trackLevels(stations);
    updateIntegrationUI(payload, balance);
    const minSoc = Math.min(...stations.map((item) => safeNumber(item.soc)));
    history.push(safeNumber(totals.shortfall_mw));
    dischargeHistory.push(safeNumber(deliveredTotal));
    socHistory.push(minSoc);
    freqHistory.push(safeNumber(balance.frequency?.hz ?? 50));
    while (history.length > HISTORY_SECONDS * 2) history.shift();
    while (dischargeHistory.length > HISTORY_SECONDS * 2) dischargeHistory.shift();
    while (socHistory.length > HISTORY_SECONDS * 2) socHistory.shift();
    while (freqHistory.length > HISTORY_SECONDS * 2) freqHistory.shift();
    scheduleChart();
    renderEvents(balance.stations);
    $("conn-status").textContent = "已连接 · 500 ms";
    $("conn-status").classList.remove("is-error");
    $("rail-link").textContent = "正常";
  } catch (error) {
    $("conn-status").textContent = "暂时无法读取，正在重试";
    $("conn-status").classList.add("is-error");
    $("rail-link").textContent = "中断";
    console.warn("energy refresh failed", error);
  }
}

/* —— 交互 —— */
$("station-count").addEventListener("change", (event) => {
  stationCount = Math.max(5, Math.min(6, Number(event.target.value) || 6));
  refresh();
});
$("inject-kind").addEventListener("change", updateDevices);
$("inject-station").addEventListener("change", updateDevices);
$("inject-magnitude").addEventListener("input", () => {
  $("inject-magnitude-value").textContent = Number($("inject-magnitude").value).toFixed(2);
});
$("inject-submit").addEventListener("click", async () => {
  const station = $("inject-station").value;
  const kind = $("inject-kind").value;
  const duration = Number($("inject-duration").value) || 20;
  const magnitude = MAGNITUDE_KINDS.has(kind) ? Number($("inject-magnitude").value) : null;
  /* 统一走 Agent 链路：顶部按钮与自由 JSON 都提交到 /api/energy/signal，
     都会产生异常上报（advisory）、可按阈值触发自动切负荷，不再绕过 Agent。 */
  let signalBody;
  if (kind === "device_trip") {
    signalBody = { device: { id: $("inject-device").value, fault: "disruption", duration_seconds: duration } };
  } else if (kind === "storage_fault") {
    signalBody = { storage: { station, duration_seconds: duration } };
  } else if (kind === "line_limit") {
    signalBody = { line: { station, derate: magnitude, duration_seconds: duration } };
  } else if (kind === "load_surge") {
    signalBody = { load: { station, multiplier: 1 + magnitude, duration_seconds: duration } };
  } else if (kind === "fuel_interrupt") {
    signalBody = { fuel_interrupt: { station, duration_seconds: duration } };
  } else {
    signalBody = { kind, station, device: null, duration_seconds: duration, magnitude };
  }
  try {
    const report = await request("/api/energy/signal", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(signalBody) });
    const city = stationCache.find((item) => item.id === station)?.city || station;
    injected.set(`${kind}:${station}`, { started: Date.now(), duration });
    const suffix = magnitude === null ? "" : ` · 幅值 ${magnitude.toFixed(2)}`;
    $("inject-feedback").className = "feedback";
    $("inject-feedback").textContent = `已提交 Agent：${EVENT_LABELS[kind]} · ${city}（${duration} 秒后恢复）${suffix}` + (report?.headline ? ` · ${report.headline}` : "");
    logEvent(`注入 ${EVENT_LABELS[kind]} · ${city}（${duration} 秒${suffix}，经 Agent）`, "event");
    await refresh();
  } catch (error) {
    $("inject-feedback").className = "feedback error";
    $("inject-feedback").textContent = error.message;
  }
});

/* —— 表格排序与只看告警 —— */
const sortHeader = $("th-shortfall");
const sortMark = $("sort-mark");
function cycleSort() {
  sortDir = sortDir === 0 ? 1 : sortDir === 1 ? -1 : 0;
  sortMark.textContent = sortDir === 0 ? "" : sortDir > 0 ? "↓" : "↑";
  sortHeader.classList.toggle("is-sorted", sortDir !== 0);
  if (lastStations.length) renderStations(lastStations);
}
sortHeader.addEventListener("click", cycleSort);
sortHeader.addEventListener("keydown", (event) => {
  if (event.key === "Enter" || event.key === " ") { event.preventDefault(); cycleSort(); }
});
$("only-alarm").addEventListener("change", () => {
  onlyAlarm = $("only-alarm").checked;
  if (lastStations.length) renderStations(lastStations);
});

/* —— 预设按钮：只省两次拖拽，仍然手动注入 —— */
document.querySelectorAll(".presets button").forEach((btn) => {
  btn.addEventListener("click", () => {
    if (btn.dataset.duration) {
      $("inject-duration").value = btn.dataset.duration;
      document.querySelectorAll(".presets button[data-duration]").forEach((el) => el.classList.toggle("is-active", el === btn));
    } else if (btn.dataset.magnitude) {
      const slider = $("inject-magnitude");
      slider.value = btn.dataset.magnitude;
      $("inject-magnitude-value").textContent = Number(slider.value).toFixed(2);
      document.querySelectorAll(".presets button[data-magnitude]").forEach((el) => el.classList.toggle("is-active", el === btn));
    }
  });
});

/* 初始把与当前值一致的预设按钮点亮 */
document.querySelectorAll(".presets button[data-duration]").forEach((el) => {
  el.classList.toggle("is-active", el.dataset.duration === String(Number($("inject-duration").value)));
});
document.querySelectorAll(".presets button[data-magnitude]").forEach((el) => {
  el.classList.toggle("is-active", el.dataset.magnitude === String(Number($("inject-magnitude").value)));
});

/* —— 二级提示音：默认关，按钮开启后才响 —— */
const soundButton = $("sound-toggle");
let audioCtx = null;
function beepAlarm() {
  if (!soundOn) return;
  try {
    audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
    const osc = audioCtx.createOscillator();
    const gain = audioCtx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(880, audioCtx.currentTime);
    osc.frequency.setValueAtTime(660, audioCtx.currentTime + 0.16);
    gain.gain.setValueAtTime(0.0001, audioCtx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.22, audioCtx.currentTime + 0.03);
    gain.gain.exponentialRampToValueAtTime(0.0001, audioCtx.currentTime + 0.42);
    osc.connect(gain).connect(audioCtx.destination);
    osc.start();
    osc.stop(audioCtx.currentTime + 0.45);
  } catch (_) {}
}
function applySound(on) {
  soundOn = on;
  soundButton.setAttribute("aria-pressed", String(on));
  soundButton.textContent = on ? "声音 · 开" : "声音 · 关";
  try { localStorage.setItem("energy:sound", on ? "on" : "off"); } catch (_) {}
}
soundButton.addEventListener("click", () => applySound(!soundOn));
try { if (localStorage.getItem("energy:sound") === "on") applySound(true); } catch (_) {}

/* —— 导出本次演练记录（页面内存里的曲线 + 事件历史） —— */
$("export-log").addEventListener("click", () => {
  const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
  const data = {
    exported_at: new Date().toISOString(),
    window_seconds: HISTORY_SECONDS,
    samples: history.map((value, index) => ({
      shortfall_mw: value,
      discharge_mw: dischargeHistory[index] ?? null,
      min_soc: socHistory[index] ?? null,
      frequency_hz: freqHistory[index] ?? null,
    })),
    log: eventLog,
    stations: (lastPayload?.balance?.stations ?? lastStations ?? []).map((station) => ({
      id: station.id,
      city: station.city,
      gross_mw: lastPayload?.network?.stations?.find((row) => row.id === station.id)?.gross_mw ?? null,
      aux_mw: station.aux_mw ?? null,
      net_mw: station.net_mw ?? null,
      phase: station.phase ?? null,
      demand_mw: station.demand_mw ?? null,
      shortfall_mw: station.shortfall_mw ?? null,
    })),
  };
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = `energy-drill-${stamp}.json`;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
});

/* —— 曲线存图：把主图 + SOC 带图拼成一张 PNG（含量程与导出时间） —— */
$("export-chart").addEventListener("click", () => {
  const main = $("shortfall-chart");
  const soc = $("soc-chart");
  if (!main.width || !soc.width) return;
  /* 存图时不把“量程刚切换”的浮层一起拍进去：先按无提示重绘一次，再恢复 */
  const savedNotice = axisNotice;
  axisNotice = null;
  drawChart();
  drawSocChart();
  const k = main.width / Math.max(1, main.clientWidth);   /* 设备像素比，用来等比放大字号与留白 */
  const pad = 16 * k, titleH = 36 * k, gap = 12 * k, footH = 26 * k;
  const width = Math.max(main.width, soc.width);
  const out = document.createElement("canvas");
  out.width = width + pad * 2;
  out.height = pad + titleH + main.height + gap + soc.height + footH + pad;
  const ctx = out.getContext("2d");
  ctx.fillStyle = "#06121a";
  ctx.fillRect(0, 0, out.width, out.height);

  ctx.fillStyle = "#e8f6f2";
  ctx.font = `${15 * k}px "Microsoft YaHei", sans-serif`;
  ctx.fillText("FAS · 能源中枢 · 缺口 / 储能放电 / 最低 SOC", pad, pad + 20 * k);

  const stamp = new Date().toLocaleString("zh-CN", { hour12: false });
  ctx.drawImage(main, pad, pad + titleH);
  ctx.drawImage(soc, pad, pad + titleH + main.height + gap);

  const peak = history.reduce((best, value) => Math.max(best, value), 0);
  const dischargePeak = dischargeHistory.reduce((best, value) => Math.max(best, value), 0);
  ctx.fillStyle = "rgba(139,166,162,.85)";
  ctx.font = `${12 * k}px ui-monospace, Consolas, monospace`;
  ctx.fillText(
    `${stamp} · 量程 0–${axisScale.left.toFixed(1)} MW · 缺口峰值 ${peak.toFixed(2)} MW · 放电峰值 ${dischargePeak.toFixed(2)} MW`,
    pad,
    out.height - pad - 6 * k,
  );

  /* 图已画完，先把界面恢复成带提示的状态，再走下载 */
  axisNotice = savedNotice;
  drawChart();
  drawSocChart();

  out.toBlob((blob) => {
    if (!blob) return;
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `energy-chart-${stamp.replace(/[/\s:]/g, "-")}.png`;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }, "image/png");
});

const fxButton = $("fx-toggle");
function applyFx(on) {
  document.body.dataset.fx = on ? "on" : "off";
  fxButton.setAttribute("aria-pressed", String(on));
  fxButton.textContent = on ? "特效 · 强" : "特效 · 弱";
  try { localStorage.setItem("energy:fx", on ? "on" : "off"); } catch (_) {}
}
fxButton.addEventListener("click", () => applyFx(document.body.dataset.fx !== "on"));
try { if (localStorage.getItem("energy:fx") === "off") applyFx(false); } catch (_) {}

/* 时钟：默认跟随本机真实时间，点按钮切到“演示时钟”（从打开页面起累计的仿真时间） */
const pageStartedAt = Date.now();
let demoClock = false;

function clockText(date) {
  return date.toLocaleTimeString("zh-CN", { hour12: false });
}

function tickClock() {
  const el = $("rail-clock");
  if (!demoClock) {
    el.textContent = clockText(new Date());
    return;
  }
  const elapsed = Math.max(0, Math.floor((Date.now() - pageStartedAt) / 1000));
  const hh = String(Math.floor(elapsed / 3600)).padStart(2, "0");
  const mm = String(Math.floor((elapsed % 3600) / 60)).padStart(2, "0");
  const ss = String(elapsed % 60).padStart(2, "0");
  el.textContent = `演示 ${hh}:${mm}:${ss}`;
}

const clockButton = $("clock-toggle");
clockButton.addEventListener("click", () => {
  demoClock = !demoClock;
  clockButton.setAttribute("aria-pressed", String(demoClock));
  clockButton.textContent = demoClock ? "实时" : "演示";
  tickClock();
});
tickClock();
setInterval(tickClock, 1000);

/* —— 分层 Agent · 站控台 · 两类测试事件 —— */
let agentData = null;
let consoleStationId = null;
let pendingProposal = null;
let renderedProposalId = null;
let lastSignalHtml = "";
let lastSignalReport = null;
const AGENT_STATUS_LABEL = { normal: "正常", warn: "注意", alert: "告警", busy: "等待批准" };
const SEV_LABEL = { critical: "二级 · 先斩后奏", warn: "一级 · 等待确认", info: "提示", error: "拒绝" };

function esc(text) {
  return String(text ?? "").replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch]));
}

function renderConsole() {
  if (!agentData || !(agentData.stations || []).length) return;
  const allStations = agentData.stations;
  if (!consoleStationId || !allStations.some((s) => s.id === consoleStationId)) {
    consoleStationId = allStations.some((s) => s.id === "station-03") ? "station-03" : allStations[0].id;
  }
  const select = $("console-station");
  const optionKey = allStations.map((s) => `${s.id}:${s.city}`).join("|");
  if (select.dataset.key !== optionKey) {
    select.dataset.key = optionKey;
    select.innerHTML = allStations.map((s) => `<option value="${s.id}">${esc(s.city)}（${s.id}）</option>`).join("");
  }
  select.value = consoleStationId;
  const station = allStations.find((s) => s.id === consoleStationId);
  const devices = (agentData.devices || []).filter((d) => d.station_id === station.id);
  const dev = devices[0];
  const storageText = (station.active_events || []).includes("storage_fault")
    ? "退出运行"
    : (station.delivered_mw > 0.005 ? "放电中" : (safeNumber(station.soc) >= 0.999 ? "满电待机" : "回充"));
  const activeEvents = station.active_events || [];
  const eventText = activeEvents.length > 1
    ? `<div class="sev-warn">该站当前叠加 ${activeEvents.length} 个事件：${activeEvents.map((kind) => esc(EVENT_LABELS[kind] || kind)).join("、")}</div>`
    : activeEvents.length === 1
      ? `<div>当前事件：${esc(EVENT_LABELS[activeEvents[0]] || activeEvents[0])}</div>`
      : "";
  const health = agentData.health || {};
  const baselineLabel = health.baseline_source === "design_defaults" ? "设计默认" : (health.baseline_source || "—");
  const pulseList = Array.isArray(health.pulses_active) && health.pulses_active.length ? health.pulses_active.join("、") : "无";
  const healthText = health.curtailed_mw !== undefined
    ? `<div class="health-line">全网弃电 ${fixed(health.curtailed_mw)} MW · 最高负载支路 ${esc(health.max_loading_line || "—")} ${(Number(health.max_loading || 0) * 100).toFixed(0)}% · 最低 SOC ${(Number(health.soc_min ?? 0) * 100).toFixed(1)}%（约 ${Math.round(Number(health.soc_charge_eta_seconds) || 0)} s 回满） · 判级基线 ${baselineLabel} · 运行中脉冲 ${esc(pulseList)}</div>`
    : "";
  $("console-detail").innerHTML = `${healthText}`
    + `<div>${esc(station.city)} · 等级 ${station.level} · 并网系数 ${fixed(station.net_fraction)}</div>`
    + `<div>净出力 ${fixed(station.net_mw)} MW（毛电 ${fixed(station.gross_mw)} / 厂用 ${fixed(station.aux_mw)}）</div>`
    + `<div>负荷 ${fixed(station.demand_mw)} MW · 缺口 ${fixed(station.shortfall_mw)} MW · 受入 ${fixed(station.import_mw)} MW</div>`
    + `<div>储能 ${fixed(station.storage_power_mw)} MW · SOC ${(safeNumber(station.soc) * 100).toFixed(1)}% · ${storageText}</div>`
    + eventText
    + `<div>${Number(station.shed_ratio) > 0 ? `已自动切负荷 ${Math.round(Number(station.shed_ratio) * 100)}%（先斩后奏）` : "未触发自动切负荷"}</div>`;
  const form = $("console-device-form");
  if (!dev) {
    form.innerHTML = "<span>该站暂无直连聚变装置。</span>";
    return;
  }
  if (form.dataset.device !== dev.id) {
    form.dataset.device = dev.id;
    form.dataset.dirty = "0";
    form.innerHTML = `<span>${esc(dev.id)}（${esc(dev.type)} · ${esc(dev.phase)} · 毛电 ${fixed(dev.gross_mw)} MW）</span>
      <label>te<input id="console-te" type="number" step="0.1" min="2" max="80" value="${dev.inputs.te}"></label>
      <label>ti<input id="console-ti" type="number" step="0.1" min="2" max="80" value="${dev.inputs.ti}"></label>
      <label>ne<input id="console-ne" type="number" step="0.1" min="2" max="30" value="${dev.inputs.ne}"></label>
      <button id="console-apply" type="button">应用参数</button>
      <span id="console-feedback"></span>`;
    ["console-te", "console-ti", "console-ne"].forEach((id) => {
      $(id).addEventListener("input", () => { form.dataset.dirty = "1"; });
    });
    $("console-apply").addEventListener("click", async () => {
      try {
        const body = {
          te: Number($("console-te").value),
          ti: Number($("console-ti").value),
          ne: Number($("console-ne").value),
        };
        const result = await request(`/api/digital-twin/devices/${dev.id}/inputs`, {
          method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
        });
        form.dataset.dirty = "0";
        $("console-feedback").textContent = `已应用，毛电 ${fixed(result.outputs.gross_electric_mwe)} MW`;
        refreshAgent();
        refresh();
      } catch (error) {
        $("console-feedback").textContent = `失败：${error.message}`;
      }
    });
  } else {
    form.querySelector("span").textContent = `${dev.id}（${dev.type} · ${dev.phase} · 毛电 ${fixed(dev.gross_mw)} MW）`;
    const editing = form.contains(document.activeElement);
    if (form.dataset.dirty !== "1" && !editing) {
      $("console-te").value = dev.inputs.te;
      $("console-ti").value = dev.inputs.ti;
      $("console-ne").value = dev.inputs.ne;
    }
  }
}

function renderProposal(proposal) {
  const box = $("request-result");
  if (!proposal) {
    renderedProposalId = null;
    if (agentData?.last_result) {
      box.innerHTML = `<div class="sev-ok">${esc(agentData.last_result.message)}</div>`;
    } else {
      box.textContent = "暂无需求。提交后 Agent 将给出多个方案、推荐项与风险。";
    }
    return;
  }
  pendingProposal = proposal;
  renderedProposalId = proposal.id;
  box.innerHTML = `<div>需求：${esc(proposal.request)}（基线毛电 ${fixed(proposal.baseline.gross_mw)} MW）</div>`
    + proposal.options.map((option) => `
      <div class="opt ${option.recommended ? "recommended" : ""}">
        <b>方案 ${option.id} · ${esc(option.label)}${option.recommended ? " ★ 推荐" : ""}</b>
        <div>参数 → te ${option.changes.te} / ti ${option.changes.ti} / ne ${option.changes.ne}</div>
        <div>预计毛电 ${fixed(option.predicted_gross_mw)} MW（${option.delta_mw >= 0 ? "+" : ""}${option.delta_mw.toFixed(3)} MW）${option.not_online ? ` · 装置当前未并网，模型静态估算 ${fixed(option.theoretical_gross_mw)} MW` : ""}</div>
        <div>风险（${esc(option.risk.level)}）：${esc(option.risk.text)}</div>
        <button type="button" data-approve="${option.id}">批准执行${option.recommended ? "" : ""}</button>
      </div>`).join("")
    + `<button type="button" data-reject="1">否决需求</button>`;
}

function advisoryHtml(advisory) {
  if (!advisory) return "暂无异常上报。";
  return `<div><b>${esc(advisory.message)}</b></div>`
    + (advisory.findings || []).map((f) => `
      <div class="opt">
        <div class="sev-${f.severity === "critical" ? "critical" : f.severity === "warn" ? "warn" : "ok"}">[${esc(SEV_LABEL[f.severity] || f.severity)}] ${esc(f.title)}</div>
        <div>${esc(f.detail)}</div>
        <div>建议：${esc(f.suggestion)}</div>
      </div>`).join("")
    + (advisory.autonomous || []).map((a) => `<div class="sev-critical">已执行：${esc(a.action)} — ${esc(a.detail)}</div>`).join("")
    + (advisory.suggested_action
      ? (advisory.resolution
        ? `<div class="sev-ok">${esc(advisory.resolution_note || advisory.resolution)}</div>`
        : `<div class="sev-warn">待人类确认方案：${esc(advisory.suggested_action.label)}</div>
           <button type="button" data-advisory-approve="${advisory.id}">批准执行</button>
           <button type="button" data-advisory-dismiss="${advisory.id}">忽略</button>`)
      : "");
}

function renderAgent(data) {
  agentData = data;
  const coord = data.agents.coordinator;
  const top = $("agent-top");
  top.className = `agent-node agent-top status-${coord.status}`;
  $("agent-top-status").textContent = AGENT_STATUS_LABEL[coord.status] || coord.status;
  $("agent-utterance").textContent = coord.utterance;
  $("agent-children").innerHTML = data.agents.children.map((child) => `
    <div class="agent-child status-${child.status}">
      <b>${esc(child.name)} · ${esc(AGENT_STATUS_LABEL[child.status] || child.status)}</b>
      <span>${esc(child.note)}</span>
      <span>${esc(child.metric)}</span>
    </div>`).join("");
  const devSelect = $("request-device");
  if (!devSelect.options.length) {
    devSelect.innerHTML = data.devices.map((d) => `<option value="${d.id}">${esc(d.id)}（${esc(d.type)}）</option>`).join("");
    if (data.devices.some((d) => d.id === "stellarator-01")) devSelect.value = "stellarator-01";
  }
  renderConsole();
  if (data.pending) {
    pendingProposal = data.pending;
    if (renderedProposalId !== data.pending.id) renderProposal(data.pending);
  } else if (pendingProposal) {
    pendingProposal = null;
    renderProposal(null);
  }
  const latest = lastSignalReport || (data.advisories || [])[(data.advisories || []).length - 1];
  let extra = "";
  if (latest && (latest.autonomous || []).some((item) => item.action === "自动切负荷") && !Object.keys(data.auto_shed || {}).length) {
    extra = `<div class="sev-ok">当前无生效中的自动切负荷：异常已到期，负荷已自动恢复。</div>`;
  }
  const signalHtml = advisoryHtml(latest) + extra;
  if (signalHtml !== lastSignalHtml) {
    lastSignalHtml = signalHtml;
    $("signal-result").innerHTML = signalHtml;
  }
}

async function refreshAgent() {
  try {
    renderAgent(await request("/api/energy/agent"));
  } catch (error) {
    console.warn("agent refresh failed", error);
  }
}

$("console-station").addEventListener("change", (event) => {
  consoleStationId = event.target.value;
  renderConsole();
});

$("request-submit").addEventListener("click", async () => {
  const deviceId = $("request-device").value;
  const device = (agentData?.devices || []).find((d) => d.id === deviceId);
  try {
    const proposal = await request("/api/energy/request", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        station: device?.station_id || "station-03",
        device: deviceId,
        direction: $("request-dir").value,
        change_percent: Number($("request-pct").value),
      }),
    });
    renderProposal(proposal);
    refreshAgent();
  } catch (error) {
    $("request-result").innerHTML = `<div class="sev-critical">提交失败：${esc(error.message)}</div>`;
  }
});

$("request-result").addEventListener("click", async (event) => {
  const button = event.target.closest("button");
  if (!button || !pendingProposal) return;
  try {
    if (button.dataset.approve) {
      const result = await request(`/api/energy/request/${pendingProposal.id}/approve`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ option_id: button.dataset.approve }),
      });
      pendingProposal = null;
      $("request-result").innerHTML = `<div class="sev-ok">${esc(result.message)}</div>`;
      refreshAgent();
      refresh();
    } else if (button.dataset.reject) {
      const result = await request(`/api/energy/request/${pendingProposal.id}/reject`, { method: "POST" });
      pendingProposal = null;
      $("request-result").innerHTML = `<div class="sev-warn">${esc(result.message)}</div>`;
      refreshAgent();
    }
  } catch (error) {
    $("request-result").innerHTML = `<div class="sev-critical">操作失败：${esc(error.message)}</div>`;
    pendingProposal = null;
    renderedProposalId = null;
    refreshAgent();
  }
});

$("signal-submit").addEventListener("click", async () => {
  let body;
  try {
    body = JSON.parse($("signal-json").value);
  } catch (error) {
    $("signal-result").innerHTML = `<div class="sev-critical">JSON 解析失败：${esc(error.message)}</div>`;
    return;
  }
  try {
    const report = await request("/api/energy/signal", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    lastSignalReport = report;
    $("signal-result").innerHTML = advisoryHtml(report);
    refreshAgent();
    refresh();
  } catch (error) {
    $("signal-result").innerHTML = `<div class="sev-critical">提交失败：${esc(error.message)}</div>`;
  }
});

$("signal-result").addEventListener("click", async (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  try {
    if (button.dataset.advisoryApprove) {
      await request(`/api/energy/advisory/${button.dataset.advisoryApprove}/approve`, { method: "POST" });
    } else if (button.dataset.advisoryDismiss) {
      await request(`/api/energy/advisory/${button.dataset.advisoryDismiss}/dismiss`, { method: "POST" });
    } else {
      return;
    }
    lastSignalReport = null;
    await refreshAgent();
    refresh();
  } catch (error) {
    lastSignalReport = null;
    await refreshAgent();
    $("signal-result").insertAdjacentHTML("beforeend", `<div class="sev-critical">操作失败：${esc(error.message)}</div>`);
  }
});

window.addEventListener("resize", scheduleChart);
refresh();
setInterval(refresh, 500);
refreshAgent();
setInterval(refreshAgent, 2000);
refreshPlan();
setInterval(refreshPlan, 2000);
scheduleChart();
