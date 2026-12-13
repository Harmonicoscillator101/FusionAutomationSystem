const STATION_DEVICES = { "station-01": ["tokamak-01"], "station-02": ["tokamak-02"], "station-03": ["stellarator-01"], "station-04": ["frc-01"] };
const EVENT_LABELS = { device_trip: "装置跳机", storage_fault: "储能故障", line_limit: "线路受限", load_surge: "城市负荷突增", fuel_interrupt: "燃料供应中断" };
const LEVEL_LABELS = ["正常", "一级告警", "二级紧急"];
const HISTORY_SECONDS = 90;
const history = [];
const injected = new Map();
let stationCache = [];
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
  $("inject-submit").disabled = !station || unavailable;
  if (unavailable) $("inject-feedback").textContent = "该站暂无装置，不能注入装置跳机";
  else if ($("inject-feedback").textContent.includes("暂无装置")) $("inject-feedback").textContent = "";
}

function renderStatus(totals) {
  const level = Math.max(0, Math.min(2, Number(totals.max_level) || 0));
  const badge = $("max-level");
  badge.textContent = LEVEL_LABELS[level];
  badge.className = `tone-${level}`;
  $("tile-level").className = `tile level-${level}`;
  $("total-shortfall").textContent = fixed(totals.shortfall_mw);
  $("total-demand").textContent = fixed(totals.demand_mw);
  $("active-count").textContent = String(totals.active_event_count || 0);
}

function renderStations(stations) {
  const rows = $("station-rows");
  stations.forEach((station) => {
    let row = rows.querySelector(`[data-station="${station.id}"]`);
    if (!row) {
      row = document.createElement("tr");
      row.dataset.station = station.id;
      row.innerHTML = `<td data-col="name"></td><td data-col="net"></td><td data-col="import"></td><td data-col="demand"></td><td data-col="shortfall"></td><td data-col="soc"></td><td data-col="events"></td>`;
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
    row.querySelector('[data-col="net"]').textContent = fixed(station.net_mw);
    const importCell = row.querySelector('[data-col="import"]');
    importCell.textContent = fixed(station.import_mw);
    importCell.style.color = Number(fixed(station.import_mw)) > 0.005 ? "var(--muted)" : "";
    row.querySelector('[data-col="demand"]').textContent = fixed(station.demand_mw);
    const shortfall = fixed(station.shortfall_mw);
    const cell = row.querySelector('[data-col="shortfall"]');
    cell.textContent = shortfall;
    cell.style.color = Number(shortfall) > 0.005 ? "var(--amber)" : "";
    row.querySelector('[data-col="soc"]').textContent = `${(safeNumber(station.soc) * 100).toFixed(0)}%`;
    row.querySelector('[data-col="events"]').textContent = station.active_events?.map((kind) => EVENT_LABELS[kind] || kind).join("，") || "—";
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

  const padL = 44, padR = 12, padT = 16, padB = 24;
  const plotW = width - padL - padR, plotH = height - padT - padB;
  const peak = history.reduce((best, value) => Math.max(best, value), 0);
  const max = Math.max(0.1, peak * 1.2);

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
  ctx.fillText("0 s", padL, height - 8);
  ctx.textAlign = "right";
  ctx.fillText(`${HISTORY_SECONDS} s`, padL + plotW, height - 8);
  ctx.fillText("MW", width - 4, 12);
  ctx.textAlign = "left";

  if (!history.length) return;
  if (peak <= 0.005) {
    ctx.fillStyle = "rgba(139,166,162,.72)";
    ctx.textAlign = "center";
    ctx.fillText("近 90 秒无缺口", padL + plotW / 2, padT + plotH / 2);
    ctx.textAlign = "left";
    return;
  }
  const slots = HISTORY_SECONDS * 2;                       /* 每 500 ms 一个采样点 */
  const xAt = (index) => padL + plotW * (1 - (history.length - 1 - index) / (slots - 1));
  const yAt = (value) => padT + plotH * (1 - value / max);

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

  if (!alarmed) {
    ctx.fillStyle = "rgba(139,166,162,.72)";
    ctx.textAlign = "center";
    ctx.fillText("近 90 秒无缺口", padL + plotW / 2, padT + plotH / 2);
    ctx.textAlign = "left";
  }
}

function scheduleChart() {
  if (!chartFrame) chartFrame = requestAnimationFrame(() => { chartFrame = 0; drawChart(); });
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

async function refresh() {
  if (document.hidden) return;
  try {
    const payload = await request("/api/network");
    const balance = payload.balance;
    setupStations(balance.stations);
    renderStatus(balance.totals);
    renderStations(balance.stations);
    history.push(safeNumber(balance.totals.shortfall_mw));
    while (history.length > HISTORY_SECONDS * 2) history.shift();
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
$("inject-kind").addEventListener("change", updateDevices);
$("inject-station").addEventListener("change", updateDevices);
$("inject-submit").addEventListener("click", async () => {
  const station = $("inject-station").value;
  const kind = $("inject-kind").value;
  const duration = Number($("inject-duration").value) || 20;
  const body = { kind, station, device: kind === "device_trip" ? $("inject-device").value : null, duration_seconds: duration };
  try {
    await request("/api/inject", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const city = stationCache.find((item) => item.id === station)?.city || station;
    injected.set(`${kind}:${station}`, { started: Date.now(), duration });
    $("inject-feedback").className = "feedback";
    $("inject-feedback").textContent = `已注入：${EVENT_LABELS[kind]} · ${city}（${duration} 秒后恢复）`;
    await refresh();
  } catch (error) {
    $("inject-feedback").className = "feedback error";
    $("inject-feedback").textContent = error.message;
  }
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

function tickClock() {
  $("rail-clock").textContent = new Date().toLocaleTimeString("zh-CN", { hour12: false });
}
tickClock();
setInterval(tickClock, 1000);

window.addEventListener("resize", scheduleChart);
refresh();
setInterval(refresh, 500);
scheduleChart();
