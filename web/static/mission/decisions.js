import { phases } from "../device-phases.js";

const $ = id => document.getElementById(id);
const api = "/api/ai-mission/tasks";
const statuses = { awaiting_approval: "等待人工审批", executed: "已执行", rejected: "已驳回", stale: "方案已失效", blocked: "当前不可执行", failed: "执行失败" };
const actions = { set_inputs: "调整装置参数", start_pulse: "启动托卡马克脉冲", stop_pulse: "停止托卡马克脉冲", dispatch: "电网调度规划" };
const fuels = { dt: "D–T", dhe3: "D–³He" };
let catalog = [], tasks = [], selectedTask = null, selectedPlan = null, source = null;
let busy = false, readingDevice = false, listPending = false, deviceRequest = 0, gridRequest = 0;
let currentView = new URLSearchParams(location.search).get("view") || "live";
let preferredTask = new URLSearchParams(location.search).get("task");
let lastTaskKey = "";
let lastHistoryKey = "";
let listTag = null;
let selectionVersion = 0;

function node(tag, text, className) {
  const result = document.createElement(tag);
  if (text !== undefined && text !== null) result.textContent = String(text);
  if (className) result.className = className;
  return result;
}
function number(value, unit = "") {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  const formatted = value !== 0 && Math.abs(value) < 0.001 ? value.toExponential(2) : value.toLocaleString("zh-CN", { maximumFractionDigits: 3 });
  return `${formatted}${unit ? " " + unit : ""}`;
}
function time(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? String(value) : date.toLocaleString("zh-CN", { hour12: false });
}
function message(text, kind = "error") {
  for (const id of ["task-message", "approval-message"]) {
    $(id).textContent = text;
    $(id).dataset.kind = kind;
    $(id).hidden = !text;
  }
}
async function request(url, options = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 15000);
  try {
    const response = await fetch(url, { ...options, signal: controller.signal, headers: { "Content-Type": "application/json", ...options.headers }, cache: "no-store" });
    if (response.status === 304 && url === api) return null;
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      let detail = typeof data?.detail === "string" ? data.detail : null;
      if (Array.isArray(data?.detail)) detail = data.detail.map(issue => `${issue.loc?.slice(1).join(".") || "输入"}：${issue.msg}`).join("；");
      throw new Error(detail || `请求未完成（HTTP ${response.status}），请检查服务状态。`);
    }
    if (data === null) throw new Error("服务未返回有效状态，请刷新后核对。");
    if (url === api && !options.method) return { ...data, etag: response.headers.get("ETag") };
    return data;
  } catch (error) {
    if (error.name === "AbortError") throw new Error("请求超时，结果尚未确认。请先刷新任务记录，避免重复提交。");
    throw error;
  } finally { clearTimeout(timer); }
}
function navigate(view) { window.dispatchEvent(new CustomEvent("fas:navigate", { detail: { view } })); }
function rememberTask(id) {
  const url = new URL(location.href);
  if (id) url.searchParams.set("task", id); else url.searchParams.delete("task");
  if (id && selectedPlan) url.searchParams.set("plan", selectedPlan); else url.searchParams.delete("plan");
  history.replaceState(null, "", url);
}
function selectedDevice() { return catalog.find(device => device.id === $("task-device").value); }
function chosenPlan() { return selectedTask?.plans.find(plan => plan.id === selectedPlan); }
function taskLabel(task) {
  const deviceName = task.baseline?.device?.name || task.device_id;
  const stations = task.baseline?.network?.totals.station_count;
  const target = task.scope === "grid" ? (stations ? `${stations} 座电站` : "全电网") : deviceName || "装置";
  return `${target} · ${actions[task.action] || task.action}`;
}
function definitionList(pairs) {
  const list = node("dl", null, "parameters");
  for (const [label, value] of pairs) {
    const item = node("div"); item.append(node("dt", label), node("dd", value)); list.append(item);
  }
  return list;
}
function inputPairs(inputs) {
  if (!inputs) return [];
  return [["燃料", fuels[inputs.fuel] || inputs.fuel || "—"], ["电子温度 Tₑ", number(inputs.te, "keV")], ["离子温度 Tᵢ", number(inputs.ti, "keV")], ["电子密度", number(inputs.ne, "×10¹⁹ m⁻³")]];
}
function snapshotNode(frame) {
  const block = node("div", null, "decision-snapshot");
  if (!frame) { block.append(node("p", "尚无模型快照。", "decision-help")); return block; }
  block.append(definitionList([
    ["装置", frame.device?.name || frame.device?.id || "—"],
    ["阶段", phases[frame.phase || frame.pulse?.phase || "steady"] || frame.phase || "—"],
    ["工况版本", frame.revision == null ? "—" : `v${frame.revision}`],
    ["当前模型毛电功率", number(frame.outputs?.gross_electric_mwe, "MWe")],
    ["实际离子温度", number((frame.actual_inputs || frame.pulse?.actual_inputs || frame.inputs)?.ti, "keV")],
    ["保护锁定", frame.demo?.fault ? "已锁定" : "未锁定"],
  ]));
  block.append(node("p", "设定工况", "decision-help"), definitionList(inputPairs(frame.inputs)));
  return block;
}
function gapText(delta) {
  if (!Number.isFinite(delta)) return "—";
  if (delta === 0) return "与目标一致";
  return `${delta > 0 ? "低于" : "高于"}目标 ${number(Math.abs(delta), "MW")}`;
}
function networkNode(network, target) {
  const block = node("div", null, "decision-snapshot");
  if (!network) return block;
  const { totals, stations } = network;
  block.append(definitionList([
    ["电站数量", `${totals.station_count} 座`], ["接入装置", `${totals.device_count} 台`],
    ["毛电功率", number(totals.gross_mw, "MW")], ["当前上网功率", number(totals.net_mw, "MW")],
    ["目标净供电功率", number(target, "MW")], ["供电差额", gapText(Number((target - totals.net_mw).toFixed(3)))],
  ]));
  const rows = node("ul", null, "decision-stations");
  for (const station of stations) {
    const row = node("li");
    row.append(node("span", station.name), node("strong", station.device_count ? number(station.net_mw, "MW") : "未接入"));
    rows.append(row);
  }
  block.append(rows);
  return block;
}
let gridSnapshot = null;
function renderGrid() {
  $("task-grid-state").replaceChildren(networkNode(gridSnapshot, $("task-grid-target").valueAsNumber));
}
async function readGrid() {
  const token = ++gridRequest;
  gridSnapshot = null;
  renderGrid();
  $("task-grid-status").textContent = "正在读取电站出力";
  try {
    const data = await request(`/api/network?stations=${$("task-stations").value}`);
    if (token !== gridRequest) return;
    gridSnapshot = data.network;
    renderGrid();
    $("task-grid-status").textContent = `采样于 ${time(data.updated_at)}`;
  } catch (error) {
    if (token === gridRequest) $("task-grid-status").textContent = `读取失败，${error.message}`;
  }
}
function setControls() {
  const grid = $("task-scope").value === "grid";
  const device = selectedDevice();
  const parameters = !grid && $("task-action").value === "set_inputs";
  $("task-device-label").hidden = grid;
  $("task-action-label").hidden = grid;
  $("task-grid-notice").hidden = !grid;
  $("task-grid-label").hidden = !grid;
  $("task-stations-label").hidden = !grid;
  $("task-stations").disabled = busy || !grid;
  $("task-grid-reference").hidden = !grid;
  $("task-device-reference").hidden = grid;
  $("task-inputs").hidden = !parameters;
  $("task-inputs").disabled = busy || readingDevice || !parameters || !source;
  $("task-grid-target").disabled = busy || !grid;
  $("task-scope").disabled = busy;
  $("task-device").disabled = busy || grid || !catalog.length;
  $("task-action").disabled = busy || grid || !device;
  for (const option of $("task-action").options) option.disabled = option.value !== "set_inputs" && device?.type !== "tokamak";
  $("task-text").disabled = busy;
  $("task-generate").disabled = busy || (!grid && (readingDevice || !source || source.device.id !== device?.id));
  $("task-generate").textContent = busy ? "正在处理…" : grid ? "生成电网规划草稿" : "生成候选方案";
  $("task-reload-device").disabled = busy || (!grid && (readingDevice || !device));
  $("task-reload-device").textContent = grid ? "刷新电站快照" : "重新读取装置设定";
  $("decision-refresh").disabled = busy;
  $("approval-refresh").disabled = busy;
  $("approval-task-select").disabled = busy || !tasks.length;
  $("task-export").disabled = busy || !selectedTask;
  $("task-open-approval").disabled = busy || !selectedTask;
  const plan = chosenPlan();
  const awaiting = selectedTask?.status === "awaiting_approval";
  const canReject = ["awaiting_approval", "blocked"].includes(selectedTask?.status);
  $("task-approve").disabled = busy || !awaiting || !plan?.executable || selectedTask?.scope === "grid";
  $("task-reject").disabled = busy || !canReject;
  $("approval-note").disabled = busy || !canReject;
  $("task-approve").textContent = busy ? "正在处理…" : "批准并执行";
}
function beginRequest() {
  busy = true;
  listTag = null;
  ++selectionVersion;
  message("");
  setControls();
  renderPlans();
  renderHistory();
}
function endRequest() {
  busy = false;
  renderTask();
}
async function readDevice() {
  const id = $("task-device").value;
  if (!id) return;
  const token = ++deviceRequest;
  readingDevice = true; source = null;
  $("task-source-status").textContent = "正在读取当前设定";
  $("task-current-state").replaceChildren(); setControls();
  try {
    const frame = await request(`/api/digital-twin/devices/${encodeURIComponent(id)}`);
    if (token !== deviceRequest) return;
    source = frame;
    for (const key of ["fuel", "te", "ti", "ne"]) $("task-" + key).value = frame.inputs[key];
    $("task-current-state").replaceChildren(snapshotNode(frame));
    $("task-source-status").textContent = `读取于 ${new Date().toLocaleTimeString("zh-CN", { hour12: false })}`;
  } catch (error) {
    if (token !== deviceRequest) return;
    $("task-source-status").textContent = "读取失败，生成任务前需重新读取";
    message(error.message);
  } finally { if (token === deviceRequest) { readingDevice = false; setControls(); } }
}
function riskList(notes) {
  const list = node("ul");
  for (const note of notes || []) list.append(node("li", note));
  return list;
}
function previewNode(task, plan) {
  const grid = task.scope === "grid";
  const power = node("p", grid ? number(plan.preview.net_mw, "MW") : number(plan.preview.gross_electric_mwe, "MWe"), "decision-output");
  power.append(node("small", grid ? `情景上网功率 · ${gapText(plan.preview.delta_net_mw)}` : "设定工况估算毛电功率"));
  return power;
}
function renderPlans() {
  const task = selectedTask;
  $("task-empty").hidden = Boolean(task);
  $("task-recommendation").hidden = !task;
  $("task-recommendation").replaceChildren();
  if (task) $("task-recommendation").append(node("strong", `${taskLabel(task)} · ${statuses[task.status] || task.status}`), node("p", task.task_text), node("p", task.recommendation_reason || "暂无推荐方案。"));
  if (task?.scope === "grid") $("task-recommendation").append(node("p", `本次草稿目标 ${number(task.baseline.target_net_mw, "MW")} · 快照时间 ${time(task.created_at)}`));
  $("task-candidates").replaceChildren(...(task?.plans || []).map(plan => {
    const card = node("article", null, "decision-plan");
    card.classList.toggle("is-selected", plan.id === selectedPlan);
    const heading = node("div", null, "panel-heading");
    heading.append(node("h3", plan.name));
    if (plan.id === task.recommended_plan_id) heading.append(node("span", "推荐", "decision-tag"));
    card.append(heading, node("p", plan.description));
    if (plan.preview) card.append(previewNode(task, plan));
    if (plan.inputs) card.append(definitionList(inputPairs(plan.inputs)));
    card.append(riskList(plan.risk_notes));
    const reason = node("p", plan.execution_reason || (plan.executable ? "批准时重新核对执行条件。" : "当前不可执行。"), "decision-help");
    card.append(reason);
    const pick = node("button", plan.id === selectedPlan ? "已选择此方案" : "选择此方案", "button");
    pick.type = "button"; pick.setAttribute("aria-pressed", String(plan.id === selectedPlan));
    pick.disabled = busy || !["awaiting_approval", "blocked"].includes(task.status);
    pick.addEventListener("click", () => {
      if (busy || pick.disabled || task !== selectedTask) return;
      selectedPlan = plan.id;
      rememberTask(task.id);
      renderTask();
    });
    card.append(pick); return card;
  }));
}
function renderExecution(execution) {
  $("task-execution-empty").hidden = Boolean(execution);
  const container = $("task-execution-result"); container.replaceChildren();
  if (!execution) return;
  container.append(node("p", execution.summary || "已收到执行回执。", "decision-help"));
  if (!execution.noop && execution.endpoint) {
    container.append(node("code", `${execution.method} ${execution.endpoint}`, "decision-endpoint"));
  }
  const before = execution.before, after = execution.after;
  if (!before || !after) return;
  const wrap = node("div", null, "decision-comparison");
  const table = node("table");
  table.append(node("caption", execution.noop ? "本次仅记录决定，未向装置发送命令。" : "模型执行前后快照。脉冲出力仍随演示时钟变化。"));
  const header = node("tr");
  for (const title of ["核对项", "执行前", "执行后"]) { const th = node("th", title); th.scope = "col"; header.append(th); }
  const thead = node("thead"); thead.append(header); table.append(thead);
  const body = node("tbody");
  const values = frame => ({
    "装置": frame.device?.name || frame.device?.id || "—", "工况版本": `v${frame.revision}`,
    "运行阶段": phases[frame.phase || frame.pulse?.phase] || frame.phase || "—",
    "设定燃料": fuels[frame.inputs?.fuel] || "—", "设定电子温度": number(frame.inputs?.te, "keV"),
    "设定离子温度": number(frame.inputs?.ti, "keV"), "设定电子密度": number(frame.inputs?.ne, "×10¹⁹ m⁻³"),
    "模型实际离子温度": number((frame.actual_inputs || frame.pulse?.actual_inputs || frame.inputs)?.ti, "keV"),
    "当前模型毛电功率": number(frame.outputs?.gross_electric_mwe, "MWe"),
    "热储能": number(frame.outputs?.plasma_thermal_energy_mj, "MJ"), "保护锁定": frame.demo?.fault ? "已锁定" : "未锁定",
  });
  const a = values(before), b = values(after);
  for (const [label, value] of Object.entries(a)) {
    const row = node("tr"); const th = node("th", label); th.scope = "row";
    row.append(th, node("td", value), node("td", b[label], value !== b[label] ? "decision-changed" : "")); body.append(row);
  }
  table.append(body); wrap.append(table); container.append(wrap);
}
function renderAudit(task) {
  $("task-audit-list").replaceChildren(...task.events.map(event => {
    const item = node("li"); const date = node("time", time(event.at));
    if (event.at) date.dateTime = event.at;
    item.append(date, node("strong", event.title), node("p", event.detail));
    if (event.snapshot?.device || event.snapshot?.network) {
      const details = node("details");
      const snapshot = event.snapshot;
      details.append(node("summary", "查看事件时模型快照"),
        snapshot.network ? networkNode(snapshot.network, snapshot.target_net_mw) : snapshotNode(snapshot));
      item.append(details);
    }
    return item;
  }));
}
function renderTask() {
  renderPlans();
  const task = selectedTask;
  $("approval-empty").hidden = Boolean(task);
  $("approval-content").hidden = !task;
  if (task) {
    $("approval-task-title").textContent = taskLabel(task);
    const validity = task.status === "awaiting_approval" ? " · 自创建起 5 分钟内有效" : "";
    $("approval-task-meta").textContent = `创建于 ${time(task.created_at)}${validity} · 任务 ${task.id}`;
    $("approval-task-description").textContent = task.task_text;
    $("approval-task-status").textContent = statuses[task.status] || task.status;
    $("approval-task-status").dataset.state = task.status;
    const area = $("approval-selected-plan"); area.replaceChildren();
    const plan = chosenPlan();
    if (plan) {
      area.append(node("h3", `已选方案：${plan.name}`), node("p", plan.description, "decision-help"));
      if (plan.inputs) area.append(definitionList(inputPairs(plan.inputs)));
      if (plan.preview) area.append(previewNode(task, plan));
      area.append(riskList(plan.risk_notes));
    } else area.append(node("p", task.status === "rejected" ? "整项任务已驳回。" : "请选择一个候选方案。", "decision-help"));
    const baseline = node("details");
    baseline.append(node("summary", "查看方案生成时的参考状态"));
    if (task.scope === "device") baseline.append(snapshotNode(task.baseline));
    else {
      baseline.append(networkNode(task.baseline.network, task.baseline.target_net_mw));
    }
    area.append(baseline);
    const reasons = {
      stale: "方案已过期或工况发生变化，请重新读取设定后生成方案。",
      blocked: task.scope === "grid" ? "电网调度执行接口未接通，可保留草稿或驳回整项任务。" : plan?.execution_reason || "当前任务未满足执行条件，请查看记录中的原因。",
      failed: "执行未成功，请先核对当前模型状态与事件记录，再决定下一步操作。",
      rejected: "任务已驳回，未执行任何方案。",
      executed: "已取得执行回执。请核对下方参数、模型输出和阶段。",
    };
    $("approval-execution-hint").textContent = reasons[task.status] || plan?.execution_reason || "批准时服务端会再次核对版本、阶段和保护状态。";
    renderExecution(task.execution); renderAudit(task);
  }
  renderHistory(); setControls();
}
function renderHistory() {
  const key = JSON.stringify([busy, selectedTask?.id, tasks.map(task => [task.id, task.status])]);
  if (key === lastHistoryKey) return;
  lastHistoryKey = key;
  $("task-history-count").textContent = `${tasks.length} 条`;
  $("task-history-empty").hidden = tasks.length > 0;
  $("task-history-list").replaceChildren(...tasks.map(task => {
    const item = node("li"), button = node("button", null, "button");
    button.type = "button"; button.disabled = busy;
    if (task.id === selectedTask?.id) button.setAttribute("aria-current", "true");
    button.append(node("strong", taskLabel(task)), node("small", `${time(task.created_at)} · ${statuses[task.status] || task.status}`), node("small", `#${task.id.slice(0, 8)} · ${task.task_text.slice(0, 28)}`));
    button.addEventListener("click", () => chooseTask(task.id)); item.append(button); return item;
  }));
  const options = tasks.map(task => new Option(`${taskLabel(task)} · ${statuses[task.status] || task.status} · ${time(task.created_at)} · #${task.id.slice(0, 8)}`, task.id));
  if (!selectedTask) options.unshift(new Option(tasks.length ? "请选择审批任务" : "暂无任务", ""));
  $("approval-task-select").replaceChildren(...options);
  $("approval-task-select").value = selectedTask?.id || "";
}
function receiveTask(task, reset = false) {
  const changed = selectedTask?.id !== task.id;
  const query = new URLSearchParams(location.search);
  const savedPlan = query.get("task") === task.id && query.get("plan");
  selectedTask = task;
  if (task.decision) {
    selectedPlan = task.decision.plan_id || null;
    $("approval-note").value = task.decision.note || "";
  } else if (changed || reset || !task.plans.some(plan => plan.id === selectedPlan)) {
    selectedPlan = task.plans.find(plan => plan.id === savedPlan)?.id || task.recommended_plan_id || task.plans[0]?.id || null;
    $("approval-note").value = "";
  }
  const index = tasks.findIndex(entry => entry.id === task.id);
  if (index < 0) tasks.unshift(task); else tasks[index] = task;
  preferredTask = task.id; rememberTask(task.id); lastTaskKey = JSON.stringify(task); renderTask();
}
async function chooseTask(id) {
  if (busy || !id) return;
  beginRequest();
  $("approval-task-select").value = id;
  $("approval-content").hidden = true;
  try {
    const task = await request(`${api}/${encodeURIComponent(id)}`);
    if (task.id !== id) throw new Error("返回的任务编号不匹配，请刷新任务记录。");
    receiveTask(task, true);
  } catch (error) {
    selectedTask = null; selectedPlan = null; lastTaskKey = ""; preferredTask = id;
    listTag = null;
    rememberTask(id);
    message(error.message);
  } finally { endRequest(); }
}
async function refreshTasks(showError = true) {
  if (listPending || busy) return;
  listPending = true;
  const version = selectionVersion;
  try {
    const result = await request(api, { headers: listTag ? { "If-None-Match": listTag } : {} });
    if (busy || version !== selectionVersion || !result) return;
    if (!Array.isArray(result.tasks)) throw new Error("任务列表格式不正确，无法读取审批记录。");
    tasks = result.tasks;
    listTag = result.etag;
    const previousId = selectedTask?.id || preferredTask;
    const next = tasks.find(task => task.id === previousId) || (!previousId ? tasks[0] : null);
    if (next) {
      if (JSON.stringify(next) !== lastTaskKey || selectedTask?.id !== next.id) receiveTask(next);
      else { renderHistory(); setControls(); }
    } else {
      if (previousId) message("原任务已不在当前服务中，服务可能已重启。请重新生成任务或选择现有记录。");
      selectedTask = null; selectedPlan = null; lastTaskKey = ""; renderTask();
    }
  } catch (error) {
    if (!busy && version === selectionVersion && (showError || ["tasks", "approval"].includes(currentView))) message(error.message);
  }
  finally { listPending = false; }
}
async function generate(event) {
  event.preventDefault();
  if (busy || !$("task-form").reportValidity()) return;
  const grid = $("task-scope").value === "grid";
  const body = { scope: grid ? "grid" : "device", action: grid ? "dispatch" : $("task-action").value, task_text: $("task-text").value.trim() };
  if (!body.task_text) { message("请填写需求说明。"); return; }
  if (grid) {
    body.target_net_mw = $("task-grid-target").valueAsNumber;
    body.stations = Number($("task-stations").value);
  } else {
    if (readingDevice || !source || source.device.id !== $("task-device").value) { message("请先重新读取目标装置状态。"); return; }
    body.device_id = source.device.id;
    body.expected_revision = source.revision;
    if (body.action === "set_inputs") body.target_inputs = { fuel: $("task-fuel").value, te: $("task-te").valueAsNumber, ti: $("task-ti").valueAsNumber, ne: $("task-ne").valueAsNumber };
  }
  beginRequest();
  try {
    const task = await request(api, { method: "POST", body: JSON.stringify(body) });
    receiveTask(task, true);
    if (grid) {
      ++gridRequest;
      gridSnapshot = task.baseline.network;
      renderGrid();
      $("task-grid-status").textContent = `采样于 ${time(task.created_at)}`;
    }
    message(grid ? "电网规划草稿已保存，当前不可执行。" : "候选方案已生成，装置状态尚未改变。请比较方案后进入审批。", "success");
    $("task-recommendation").scrollIntoView?.({ block: "start" });
  } catch (error) { message(error.message); }
  finally { endRequest(); }
}
async function decide(action) {
  const task = selectedTask, plan = chosenPlan();
  if (busy || !task || !["awaiting_approval", "blocked"].includes(task.status)) return;
  if (action === "approve" && (task.status !== "awaiting_approval" || !plan?.executable || task.scope === "grid")) return;
  const body = { action, note: $("approval-note").value.trim() };
  if (action === "approve") body.plan_id = plan.id;
  beginRequest();
  try {
    receiveTask(await request(`${api}/${encodeURIComponent(task.id)}/decision`, { method: "POST", body: JSON.stringify(body) }));
    message(action === "approve" ? "已取得执行回执，请核对下方前后快照。" : "任务已驳回，未执行任何方案。", "success");
  } catch (error) {
    message(error.message);
    try { receiveTask(await request(`${api}/${encodeURIComponent(task.id)}`)); } catch { /* Keep the last verified record and the original error. */ }
  } finally {
    if (action === "approve" && task.device_id === $("task-device").value && !selectedTask?.execution?.noop) {
      ++deviceRequest;
      readingDevice = false;
      source = null;
      $("task-source-status").textContent = "请重新读取装置设定后再创建任务";
      $("task-current-state").replaceChildren();
    }
    endRequest();
  }
}
function exportTask() {
  if (!selectedTask) return;
  const data = { exported_at: new Date().toISOString(), notice: "AI Mission 模型演示任务与审批记录", task: selectedTask };
  const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
  const link = node("a"); link.href = url; link.download = `fas-ai-task-${selectedTask.id}.json`; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1500);
}
$("task-scope").addEventListener("change", () => {
  setControls();
  if ($("task-scope").value === "grid") readGrid();
});
$("task-stations").addEventListener("change", readGrid);
$("task-grid-target").addEventListener("input", renderGrid);
$("task-action").addEventListener("change", setControls);
$("task-device").addEventListener("change", () => {
  if (selectedDevice()?.type !== "tokamak") $("task-action").value = "set_inputs";
  readDevice();
});
$("task-reload-device").addEventListener("click", () => $("task-scope").value === "grid" ? readGrid() : readDevice());
$("task-form").addEventListener("submit", generate);
$("task-open-approval").addEventListener("click", () => navigate("approval"));
$("approval-task-select").addEventListener("change", event => chooseTask(event.target.value));
$("decision-refresh").addEventListener("click", () => refreshTasks());
$("approval-refresh").addEventListener("click", () => refreshTasks());
$("task-approve").addEventListener("click", () => decide("approve"));
$("task-reject").addEventListener("click", () => decide("reject"));
$("task-export").addEventListener("click", exportTask);
window.addEventListener("fas:viewchange", event => {
  const fromLive = currentView === "live";
  currentView = event.detail.view;
  // Start a fresh form on the monitored device, preserving any existing draft.
  const id = event.detail.device;
  if (fromLive && currentView === "tasks" && !busy && !$("task-text").value && source &&
      $("task-scope").value === "device" && $("task-action").value === "set_inputs" &&
      id !== source.device.id && catalog.some(device => device.id === id) &&
      ["fuel", "te", "ti", "ne"].every(key => $("task-" + key).value === String(source.inputs[key]))) {
    $("task-device").value = id;
    readDevice();
  }
  if (["tasks", "approval"].includes(currentView)) refreshTasks(false);
});

async function start() {
  setControls();
  const loadCatalog = async () => {
    try {
      const devices = await request("/api/digital-twin/devices");
      if (!Array.isArray(devices)) throw new Error("装置目录格式不正确。");
      catalog = devices.filter(device => device.model !== null);
      $("task-device").replaceChildren(...catalog.map(device => new Option(`${device.name} · ${device.type_label}`, device.id)));
      const queryDevice = new URLSearchParams(location.search).get("device");
      if (catalog.some(device => device.id === queryDevice)) $("task-device").value = queryDevice;
      if (!catalog.length) { $("task-source-status").textContent = "尚无可用模型装置"; setControls(); return; }
      await readDevice();
    } catch (error) { $("task-source-status").textContent = "装置目录读取失败，请刷新页面重试"; message(error.message); }
  };
  await Promise.allSettled([loadCatalog(), refreshTasks(false)]);
  setControls();
}
start();
setInterval(() => { if (!document.hidden && ["tasks", "approval"].includes(currentView)) refreshTasks(false); }, 5000);
