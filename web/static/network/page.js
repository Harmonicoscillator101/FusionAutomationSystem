import { CHINA } from "/static/geo/china.js";

const SVG_NS = "http://www.w3.org/2000/svg";
const $ = (id) => document.getElementById(id);
const LEVEL_LABELS = ["正常", "一级告警", "二级紧急"];
const DEVICE_STATIONS = new Set(["station-01", "station-02", "station-03", "station-04"]);
/* 从 /energy 表格点进来时带的定位参数，只做高亮，不改数据 */
const FOCUS_ID = new URLSearchParams(location.search).get("focus");

/* 站点经纬度：只服务排布（后端 GEO 是归一化示意坐标，这里换成真实落点） */
const LONLAT = {
  "station-01": [121.55, 29.87],  // 宁波
  "station-02": [117.28, 31.86],  // 合肥
  "station-03": [104.07, 30.57],  // 成都
  "station-04": [108.94, 34.34],  // 西安
  "station-05": [114.06, 22.55],  // 深圳
  "station-06": [109.84, 40.65],  // 包头
  "station-07": [121.47, 31.23],  // 上海
  "station-08": [114.30, 30.59],  // 武汉
  "station-09": [103.83, 36.06],  // 兰州
  "station-10": [120.38, 36.07],  // 青岛
  pool: [100.10, 41.10],
};

/* 等距圆柱投影，按纬度中值校正比例；中国轮廓在 1000×625 舞台上居中（1 单位≈1 屏幕像素） */
const VIEW = { w: 1000, h: 625 };
const FRAME = { lon0: 73.0, lon1: 135.6, lat0: 17.6, lat1: 53.9 };
const KMID = Math.cos(((FRAME.lat0 + FRAME.lat1) / 2) * Math.PI / 180);
const SPAN_X = (FRAME.lon1 - FRAME.lon0) * KMID;
const MAP_W = 872;
const SCALE = MAP_W / SPAN_X;
const OX = (VIEW.w - MAP_W) / 2;
const OY = (VIEW.h - (FRAME.lat1 - FRAME.lat0) * SCALE) / 2;

function project(lon, lat) {
  return [OX + (lon - FRAME.lon0) * KMID * SCALE, OY + (FRAME.lat1 - lat) * SCALE];
}

let payload = null;
let view = "map";
try {
  if (sessionStorage.getItem("network:view") === "relationship") view = "relationship";
} catch (_) { /* 隐私模式忽略 */ }

const nodeCache = new Map();
const labelCache = new Map();
const lineCache = new Map();

const svgEl = (name) => document.createElementNS(SVG_NS, name);
const measure = document.createElement("canvas").getContext("2d");
function textWidth(text, px, bold) {
  measure.font = `${bold ? "600 " : ""}${px}px ui-monospace, "Cascadia Mono", Consolas, monospace`;
  return measure.measureText(text).width;
}

/* ---------- 静态层 ---------- */
function drawGraticule() {
  const group = $("map-graticule");
  group.replaceChildren();
  const top = OY, bottom = OY + (FRAME.lat1 - FRAME.lat0) * SCALE;
  const left = OX, right = OX + MAP_W;
  for (let lon = 80; lon <= 130; lon += 10) {
    const x = project(lon, FRAME.lat0)[0];
    const line = svgEl("line");
    line.setAttribute("x1", x); line.setAttribute("x2", x);
    line.setAttribute("y1", top - 8); line.setAttribute("y2", bottom + 8);
    group.append(line);
    const label = svgEl("text");
    label.setAttribute("x", x); label.setAttribute("y", bottom + 22);
    label.setAttribute("text-anchor", "middle");
    label.textContent = `${lon}°E`;
    group.append(label);
  }
  for (let lat = 20; lat <= 50; lat += 10) {
    const y = project(FRAME.lon0, lat)[1];
    const line = svgEl("line");
    line.setAttribute("x1", left - 8); line.setAttribute("x2", right + 8);
    line.setAttribute("y1", y); line.setAttribute("y2", y);
    group.append(line);
    const label = svgEl("text");
    label.setAttribute("x", left - 12); label.setAttribute("y", y + 3);
    label.setAttribute("text-anchor", "end");
    label.textContent = `${lat}°N`;
    group.append(label);
  }
}

function drawOutline() {
  const parts = [];
  for (const province of CHINA.provinces) {
    for (const ring of province.rings) {
      const points = ring.map(([lon, lat]) => {
        const [x, y] = project(lon, lat);
        return `${x.toFixed(1)} ${y.toFixed(1)}`;
      });
      parts.push(`M${points.join("L")}Z`);
    }
  }
  const path = svgEl("path");
  path.setAttribute("d", parts.join(""));
  path.setAttribute("class", "land");
  $("map-outline").replaceChildren(path);
}

/* ---------- 布局 ---------- */
function mapPositions() {
  const out = {};
  for (const [id, [lon, lat]] of Object.entries(LONLAT)) {
    const [x, y] = project(lon, lat);
    out[id] = { x, y };
  }
  return out;
}

let treeDepth = {};

function treePositions() {
  /* 从上级电网做 BFS 得到一棵树，再按“父节点居中于子节点”的办法排出层级 */
  const adjacency = {};
  for (const line of payload.lines) {
    (adjacency[line.a] ||= []).push(line.b);
    (adjacency[line.b] ||= []).push(line.a);
  }
  const depth = { pool: 0 };
  const kids = {};
  const queue = ["pool"];
  const seen = new Set(["pool"]);
  for (const id of queue) {
    for (const next of adjacency[id] || []) {
      if (seen.has(next)) continue;
      seen.add(next);
      depth[next] = depth[id] + 1;
      (kids[id] ||= []).push(next);
      queue.push(next);
    }
  }
  const maxDepth = Math.max(1, ...queue.map((node) => depth[node]));
  const x0 = 150, x1 = VIEW.w - 160;
  const step = (x1 - x0) / maxDepth;

  const leaves = queue.filter((node) => !kids[node] || !kids[node].length).length || 1;
  const top = 70, bottom = VIEW.h - 60;
  const gap = (bottom - top) / leaves;
  const y = {};
  let cursor = 0;
  const place = (node) => {
    const children = kids[node] || [];
    if (!children.length) {
      y[node] = top + (cursor + 0.5) * gap;
      cursor += 1;
      return y[node];
    }
    const values = children.map(place);
    y[node] = (Math.min(...values) + Math.max(...values)) / 2;
    return y[node];
  };
  place("pool");
  treeDepth = depth;

  const positions = {};
  for (const node of queue) {
    positions[node] = { x: x0 + (depth[node] || 0) * step, y: y[node] ?? VIEW.h / 2 };
  }
  return positions;
}

const positions = () => (view === "map" ? mapPositions() : treePositions());

/* ---------- 线路 ---------- */
const lineTone = (line) => (line.overloaded || line.loading >= 0.8 ? "high" : line.loading < 0.4 ? "low" : "mid");
const lineWidth = (line) => Math.min(7.5, 1.2 + Number(line.magnitude_mw || 0) * 2.6) + (line.overloaded ? 1.6 : 0);

function buildLines() {
  const group = $("map-lines");
  const flowGroup = $("map-flow");
  group.replaceChildren();
  flowGroup.replaceChildren();
  lineCache.clear();
  for (const line of payload.lines) {
    const tone = lineTone(line);
    const base = svgEl("line");
    base.setAttribute("class", `map-line loading-${tone}`);
    base.style.strokeWidth = lineWidth(line).toFixed(2);
    if (line.magnitude_mw < 0.02) base.setAttribute("stroke-dasharray", "5 6");
    if (FOCUS_ID && (line.a === FOCUS_ID || line.b === FOCUS_ID)) base.classList.add("is-focus");
    group.append(base);

    const arrow = svgEl("polygon");
    arrow.setAttribute("class", `map-arrow loading-${tone}`);
    group.append(arrow);

    const flow = svgEl("line");
    flow.setAttribute("class", "map-flow");
    flowGroup.append(flow);

    lineCache.set(`${line.a}|${line.b}`, { base, arrow, flow, line });
  }
}

function updateLines(pos) {
  for (const item of lineCache.values()) {
    const { line, base, arrow, flow } = item;
    const a = pos[line.a], b = pos[line.b];
    if (!a || !b) { base.style.display = arrow.style.display = flow.style.display = "none"; continue; }
    base.style.display = arrow.style.display = "";
    for (const el of [base, flow]) {
      el.setAttribute("x1", a.x.toFixed(1)); el.setAttribute("y1", a.y.toFixed(1));
      el.setAttribute("x2", b.x.toFixed(1)); el.setAttribute("y2", b.y.toFixed(1));
    }
    flow.style.display = line.magnitude_mw < 0.02 || view !== "map" ? "none" : "";
    flow.style.animationDuration = `${Math.max(0.9, Math.min(3.4, 2.2 - Number(line.magnitude_mw) * 1.4)).toFixed(2)}s`;

    const t = 0.46;
    const mx = a.x + (b.x - a.x) * t, my = a.y + (b.y - a.y) * t;
    const angle = Math.atan2(b.y - a.y, b.x - a.x);
    const dir = line.from === line.a ? 1 : -1;
    const size = Math.min(9, 5 + line.magnitude_mw * 1.5);
    const back = size * 0.75;
    const tip = [mx + Math.cos(angle) * size * dir, my + Math.sin(angle) * size * dir];
    const left = [mx - Math.cos(angle) * back * dir + Math.sin(angle) * back * dir,
                  my - Math.sin(angle) * back * dir - Math.cos(angle) * back * dir];
    const right = [mx - Math.cos(angle) * back * dir - Math.sin(angle) * back * dir,
                   my - Math.sin(angle) * back * dir + Math.cos(angle) * back * dir];
    arrow.setAttribute("points", [tip, left, right].map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" "));
  }
}

/* ---------- 站点 ---------- */
const nodeRadius = (node) => 6.5 + Math.min(12, Math.sqrt(Math.max(0, Number(node.export_mw) || 0)) * 9);

function buildNodes() {
  const group = $("map-nodes");
  group.replaceChildren();
  nodeCache.clear();
  for (const node of payload.nodes) {
    const g = svgEl("g");
    g.setAttribute("class", "map-node");
    g.setAttribute("tabindex", "0");
    g.setAttribute("role", "button");
    g.innerHTML = `<circle class="beam" r="16" /><circle class="halo" r="4" /><circle class="core" r="4" />`;
    g.addEventListener("mouseenter", (event) => showTip(node, event));
    g.addEventListener("mousemove", (event) => placeTip(event));
    g.addEventListener("mouseleave", hideTip);
    g.addEventListener("focus", (event) => showTip(node, event));
    g.addEventListener("blur", hideTip);
    g.addEventListener("click", () => focusNode(node));
    g.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); focusNode(node); }
    });
    group.append(g);
    nodeCache.set(node.id, {
      g,
      beam: g.querySelector(".beam"),
      halo: g.querySelector(".halo"),
      core: g.querySelector(".core"),
    });
  }

  const poolGroup = svgEl("g");
  poolGroup.setAttribute("class", "map-node pool");
  poolGroup.setAttribute("tabindex", "0");
  poolGroup.setAttribute("role", "button");
  poolGroup.innerHTML = `<circle class="halo" r="13" /><rect class="pool-box" x="-7" y="-7" width="14" height="14" />`;
  poolGroup.addEventListener("mouseenter", (event) => showTip(labelCache.get("pool")?.node, event));
  poolGroup.addEventListener("mousemove", (event) => placeTip(event));
  poolGroup.addEventListener("mouseleave", hideTip);
  group.append(poolGroup);
  nodeCache.set("pool", { g: poolGroup, beam: null, halo: poolGroup.querySelector(".halo"), core: poolGroup.querySelector(".pool-box"), isPool: true });
}

function buildLabels() {
  const group = $("map-labels");
  group.replaceChildren();
  labelCache.clear();
  const entries = payload.nodes.map((node) => ({ node, pool: false }));
  entries.push({ node: { id: "pool", city: "上级电网", level: 0, import_mw: 0, export_mw: payload.pool.injection_mw, net_mw: payload.pool.injection_mw, soc: 1 }, pool: true });
  for (const { node, pool } of entries) {
    const g = svgEl("g");
    g.setAttribute("class", pool ? "map-label pool-label" : "map-label");
    g.innerHTML = `<line class="l-lead"/><rect/><text class="l-city"/><text class="l-value"/>`;
    group.append(g);
    labelCache.set(node.id, { g, lead: g.querySelector(".l-lead"), rect: g.querySelector("rect"), city: g.querySelector(".l-city"), value: g.querySelector(".l-value"), node, pool });
    if (pool) {
      g.addEventListener("mouseenter", (event) => showTip(labelCache.get("pool").node, event));
      g.addEventListener("mousemove", (event) => placeTip(event));
      g.addEventListener("mouseleave", hideTip);
    }
  }
}

function updateNodes(pos) {
  const poolItem = nodeCache.get("pool");
  if (poolItem && pos.pool) {
    poolItem.g.setAttribute("transform", `translate(${pos.pool.x.toFixed(1)},${pos.pool.y.toFixed(1)})`);
  }
  for (const node of payload.nodes) {
    const item = nodeCache.get(node.id);
    const p = pos[node.id];
    if (!item || !p) continue;
    const level = Math.max(0, Math.min(2, Number(node.level) || 0));
    item.g.setAttribute("transform", `translate(${p.x.toFixed(1)},${p.y.toFixed(1)})`);
    item.g.classList.remove("level-0", "level-1", "level-2", "station-has-device", "station-empty", "is-focus");
    item.g.classList.add(`level-${level}`, DEVICE_STATIONS.has(node.id) ? "station-has-device" : "station-empty");
    if (FOCUS_ID && node.id === FOCUS_ID) item.g.classList.add("is-focus");
    item.g.setAttribute("aria-label", `${node.city} ${LEVEL_LABELS[level]} 净出力 ${Number(node.net_mw).toFixed(2)} 兆瓦`);
    const r = nodeRadius(node);
    item.core.setAttribute("r", r.toFixed(1));
    item.halo.setAttribute("r", (r + 4).toFixed(1));
    item.beam.setAttribute("r", (r + 9).toFixed(1));
  }
}

/* ---------- 关系视图的分层导引线 ---------- */
function drawGuides(pos) {
  const group = $("map-guides");
  group.replaceChildren();
  if (view !== "relationship") return;
  const columns = {};
  for (const [id, p] of Object.entries(pos)) (columns[p.x.toFixed(1)] ||= []).push(id);
  for (const [x, ids] of Object.entries(columns)) {
    const line = svgEl("line");
    line.setAttribute("x1", x); line.setAttribute("x2", x);
    line.setAttribute("y1", 52); line.setAttribute("y2", VIEW.h - 26);
    line.setAttribute("class", "guide-line");
    group.append(line);
    const label = svgEl("text");
    label.setAttribute("x", Number(x) + 8);
    label.setAttribute("y", VIEW.h - 10);
    label.setAttribute("class", "guide-label");
    label.textContent = `L${treeDepth[ids[0]] || 0} · ${ids.length}`;
    group.append(label);
  }
}

/* 标签贴片：量文字宽度 → 试四个方向 → 取第一个不压线不压球的 */
function updateLabels(pos) {
  const placed = [];
  const pads = 4;
  const boxes = [];
  for (const node of payload.nodes) {
    const p = pos[node.id];
    if (!p) continue;
    boxes.push({ x: p.x, y: p.y, r: nodeRadius(node) });
  }

  const overlaps = (a, b) => !(a.x + a.w + pads < b.x || b.x + b.w + pads < a.x || a.y + a.h + pads < b.y || b.y + b.h + pads < a.y);
  const hitsNode = (rect, skip) => boxes.some((box, index) => index !== skip && overlaps(rect, { x: box.x - box.r - 2, y: box.y - box.r - 2, w: box.r * 2 + 4, h: box.r * 2 + 4 }));

  const entries = [...labelCache.values()];
  entries.forEach((item, index) => {
    const p = pos[item.node.id];
    if (!p) { item.g.style.display = "none"; return; }
    item.g.style.display = "";
    if (!item.pool) {
      const fresh = payload.nodes.find((node) => node.id === item.node.id);
      if (fresh) item.node = fresh;
    }
    const inj = Number(item.node.net_mw) || 0;
    const cityText = item.pool ? "上级电网" : item.node.city;
    const valueText = item.pool
      ? `${inj >= 0 ? "送出" : "受入"} ${Math.abs(inj).toFixed(3)} MW`
      : `${inj.toFixed(2)} MW`;
    item.city.textContent = cityText;
    item.value.textContent = valueText;
    if (!item.pool) item.g.setAttribute("class", `map-label level-${Math.max(0, Math.min(2, Number(item.node.level) || 0))}`);

    const cityW = textWidth(cityText, 14, true);
    const valueW = textWidth(valueText, 12, false);
    const w = Math.ceil(Math.max(cityW, valueW)) + 14;
    const h = 33;
    const r = item.pool ? 8 : nodeRadius(item.node);

    const options = view === "relationship" ? [
      { x: p.x - w / 2, y: p.y - r - 10 - h },
      { x: p.x - w / 2, y: p.y + r + 10 },
      { x: p.x + r + 10, y: p.y - h / 2 },
      { x: p.x - r - 10 - w, y: p.y - h / 2 },
    ] : [
      { x: p.x - w / 2, y: p.y - r - 8 - h },
      { x: p.x - w / 2, y: p.y + r + 8 },
      { x: p.x + r + 8, y: p.y - h / 2 },
      { x: p.x - r - 8 - w, y: p.y - h / 2 },
      { x: p.x + r + 6, y: p.y - r - 6 - h },
      { x: p.x - r - 6 - w, y: p.y - r - 6 - h },
      { x: p.x + r + 6, y: p.y + r + 6 },
      { x: p.x - r - 6 - w, y: p.y + r + 6 },
    ];
    let chosen = null;
    for (const option of options) {
      const rect = { ...option, w, h };
      if (hitsNode(rect, boxes.findIndex((box) => box.x === p.x && box.y === p.y))) continue;
      if (placed.some((other) => overlaps(rect, other))) continue;
      chosen = rect;
      break;
    }
    if (!chosen) chosen = { ...options[0], w, h };
    placed.push(chosen);

    /* 绝对坐标写进贴片，再用一根引导线连回节点（线尾被贴片本身盖住） */
    const cx = chosen.x + w / 2;
    const cy = chosen.y + h / 2;
    const angle = Math.atan2(cy - p.y, cx - p.x);
    item.lead.setAttribute("x1", (p.x + Math.cos(angle) * (r + 2)).toFixed(1));
    item.lead.setAttribute("y1", (p.y + Math.sin(angle) * (r + 2)).toFixed(1));
    item.lead.setAttribute("x2", cx.toFixed(1));
    item.lead.setAttribute("y2", cy.toFixed(1));
    item.g.removeAttribute("transform");
    item.rect.setAttribute("x", chosen.x.toFixed(1));
    item.rect.setAttribute("y", chosen.y.toFixed(1));
    item.rect.setAttribute("width", w);
    item.rect.setAttribute("height", h);
    item.city.setAttribute("x", (chosen.x + 7).toFixed(1));
    item.city.setAttribute("y", (chosen.y + 15).toFixed(1));
    item.value.setAttribute("x", (chosen.x + 7).toFixed(1));
    item.value.setAttribute("y", (chosen.y + 28.5).toFixed(1));
    item.rect.setAttribute("fill", "rgba(6,16,23,.92)");
    item.rect.setAttribute("stroke", item.pool ? "rgba(217,233,229,.45)" : "var(--tone)");
    item.rect.setAttribute("stroke-opacity", ".5");
    item.rect.setAttribute("rx", "1");
  });
}

/* ---------- 脉冲（SMIL） ---------- */
function buildPulses(pos) {
  const group = $("map-pulses");
  group.replaceChildren();
  for (const node of payload.nodes) {
    const p = pos[node.id];
    if (!p) continue;
    const level = Math.max(0, Math.min(2, Number(node.level) || 0));
    if (!DEVICE_STATIONS.has(node.id) && level === 0) continue;
    const tone = level === 2 ? "var(--red)" : level === 1 ? "var(--amber)" : "rgba(127,227,207,.6)";
    const r0 = nodeRadius(node);
    const circle = svgEl("circle");
    circle.setAttribute("cx", p.x.toFixed(1));
    circle.setAttribute("cy", p.y.toFixed(1));
    circle.setAttribute("fill", "none");
    circle.setAttribute("stroke", tone);
    circle.setAttribute("stroke-width", level ? "1.8" : "1");
    circle.setAttribute("r", r0.toFixed(1));
    const grow = svgEl("animate");
    grow.setAttribute("attributeName", "r");
    grow.setAttribute("values", `${(r0 + 2).toFixed(1)};${(r0 + 16).toFixed(1)}`);
    grow.setAttribute("dur", level ? "1.6s" : "4.4s");
    grow.setAttribute("repeatCount", "indefinite");
    const fade = svgEl("animate");
    fade.setAttribute("attributeName", "opacity");
    fade.setAttribute("values", level ? ".6;0" : ".28;0");
    fade.setAttribute("dur", level ? "1.6s" : "4.4s");
    fade.setAttribute("repeatCount", "indefinite");
    circle.append(grow, fade);
    group.append(circle);
  }
}

/* ---------- 侧栏与指标 ---------- */
function renderList() {
  const list = $("station-list");
  if (!list.children.length) {
    for (const node of payload.nodes) {
      const li = document.createElement("li");
      li.dataset.station = node.id;
      li.tabIndex = 0;
      li.innerHTML = `<span class="place"><b></b><i></i></span><span class="nums"></span>`;
      li.addEventListener("click", () => focusNode(node));
      li.addEventListener("keydown", (event) => { if (event.key === "Enter") focusNode(node); });
      list.append(li);
    }
  }
  payload.nodes.forEach((node) => {
    const li = list.querySelector(`[data-station="${node.id}"]`);
    if (!li) return;
    const level = Math.max(0, Math.min(2, Number(node.level) || 0));
    li.className = `level-${level}${FOCUS_ID && node.id === FOCUS_ID ? " is-focus" : ""}`;
    li.querySelector("b").textContent = node.city;
    li.querySelector("i").textContent = DEVICE_STATIONS.has(node.id) ? "含装置" : "仅受电";
    li.querySelector(".nums").innerHTML = `<em>受</em>${Number(node.import_mw).toFixed(2)} <em>送</em>${Number(node.export_mw).toFixed(2)}`;
    li.title = `${node.city}：净出力 ${Number(node.net_mw).toFixed(2)} MW，负荷 ${Number(node.demand_mw).toFixed(2)} MW`;
  });
  /* 从 /energy 点进来时，把定位站那一行滚进视野，只做一次 */
  if (FOCUS_ID && !renderList.focused) {
    const target = list.querySelector(`[data-station="${FOCUS_ID}"]`);
    if (target) {
      target.scrollIntoView({ block: "nearest" });
      renderList.focused = true;
    }
  }
}

function renderTiles() {
  const maxLevel = Math.max(0, ...payload.nodes.map((node) => Number(node.level) || 0));
  const lv = $("net-level");
  lv.textContent = LEVEL_LABELS[maxLevel];
  lv.className = `tone-${maxLevel}`;
  $("tile-level").className = `tile level-${maxLevel}`;
  $("net-flow").textContent = Number(payload.totals.flow_mw).toFixed(2);
  const load = Number(payload.totals.max_loading) || 0;
  $("net-maxload").textContent = `${(load * 100).toFixed(1)}%`;
  $("tile-load").className = `tile level-${load >= 0.8 ? 2 : load >= 0.4 ? 1 : 0}`;
  $("net-curtail").textContent = Number(payload.totals.curtailed_mw).toFixed(2);
  $("rail-stations").textContent = String(payload.nodes.length);
  $("rail-lines").textContent = String(payload.lines.length);
  $("rail-view").textContent = view === "map" ? "地图" : "关系";
}

/* ---------- 提示气泡 ---------- */
function showTip(node, event) {
  if (!node) return;
  const tip = $("map-tooltip");
  const level = Math.max(0, Math.min(2, Number(node.level) || 0));
  tip.innerHTML =
    `<div class="t">${node.city}${node.name && node.name !== "pool" ? " · " + node.name.replace("聚变电站", "") : ""}</div>
     <div class="r"><b>等级</b><span class="tone-${level}">${LEVEL_LABELS[level]}</span>
     <b>净出力</b><span>${Number(node.net_mw).toFixed(3)} MW</span>
     ${Number(node.aux_mw) > 0.005 ? `<b>装置厂用</b><span>${Number(node.aux_mw).toFixed(3)} MW</span>
     <b>毛电</b><span>${Number(node.gross_mw).toFixed(3)} MW</span>` : ""}
     <b>城市负荷</b><span>${Number(node.demand_mw).toFixed(3)} MW</span>
     <b>受入</b><span>${(Number(node.import_mw) || 0).toFixed(3)} MW</span>
     <b>送出</b><span>${(Number(node.export_mw) || 0).toFixed(3)} MW</span>
     <b>SOC</b><span>${((Number(node.soc) || 0) * 100).toFixed(0)}%</span></div>`;
  tip.classList.add("map-tooltip-visible");
  if (event && event.clientX) placeTip(event);
}
function placeTip(event) {
  const frame = $("canvas-frame").getBoundingClientRect();
  const tip = $("map-tooltip");
  const x = Math.min(frame.width - 90, Math.max(90, event.clientX - frame.left));
  const y = Math.min(frame.height - 20, Math.max(110, event.clientY - frame.top));
  tip.style.left = `${x}px`;
  tip.style.top = `${y}px`;
}
function hideTip() { $("map-tooltip").classList.remove("map-tooltip-visible"); }

function focusNode(node) {
  try { sessionStorage.setItem("energy:focus", node.id); } catch (_) {}
  location.href = "/energy";
}

/* ---------- 视图切换 ---------- */
function applyView() {
  const mapSvg = $("grid-map");
  mapSvg.classList.toggle("relationship", view === "relationship");
  $("view-toggle").setAttribute("aria-pressed", String(view === "map"));
  $("view-tree").setAttribute("aria-pressed", String(view === "relationship"));
  $("view-caption").textContent = view === "map" ? "省界示意 · 等距圆柱投影" : "BFS 层级 · 上级电网为根";
  $("rail-view").textContent = view === "map" ? "地图" : "关系";
  hideTip();
  if (!payload) return;
  const pos = positions();
  drawGuides(pos);
  updateLines(pos);
  updateNodes(pos);
  updateLabels(pos);
  buildPulses(pos);
}

function rebuild() {
  if (!nodeCache.size) buildNodes();
  if (!labelCache.size) buildLabels();
  if (!lineCache.size) buildLines();
  const pos = positions();
  drawGuides(pos);
  updateLines(pos);
  updateNodes(pos);
  updateLabels(pos);
  buildPulses(pos);
}

/* ---------- 数据 ---------- */
async function fetchLines() {
  const response = await fetch("/api/network/lines", { cache: "no-store" });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

async function refresh() {
  if (document.hidden) return;
  try {
    payload = await fetchLines();
    renderTiles();
    renderList();
    rebuild();
    $("net-conn").textContent = "已连接 · 500 ms";
    $("net-conn").classList.remove("is-error");
  } catch (error) {
    $("net-conn").textContent = "暂时无法读取，正在重试";
    $("net-conn").classList.add("is-error");
    console.warn("network refresh failed", error);
  }
}

/* ---------- 交互 ---------- */
$("view-toggle").addEventListener("click", () => {
  view = "map";
  try { sessionStorage.setItem("network:view", "map"); } catch (_) {}
  applyView();
});
$("view-tree").addEventListener("click", () => {
  view = "relationship";
  try { sessionStorage.setItem("network:view", "relationship"); } catch (_) {}
  applyView();
});

const fxButton = $("fx-toggle");
function applyFx(on) {
  document.body.dataset.fx = on ? "on" : "off";
  fxButton.setAttribute("aria-pressed", String(on));
  fxButton.textContent = on ? "特效 · 强" : "特效 · 弱";
  try { localStorage.setItem("network:fx", on ? "on" : "off"); } catch (_) {}
}
fxButton.addEventListener("click", () => applyFx(document.body.dataset.fx !== "on"));
try { if (localStorage.getItem("network:fx") === "off") applyFx(false); } catch (_) {}

function tickClock() {
  $("hud-clock").textContent = new Date().toLocaleTimeString("zh-CN", { hour12: false });
}
tickClock();
setInterval(tickClock, 1000);

drawGraticule();
drawOutline();
applyView();
refresh();
setInterval(refresh, 500);
