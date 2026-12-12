import { phases } from "../device-phases.js";

const $ = id => document.getElementById(id);
const api = "/api/ai-mission/tasks";
const statuses = { awaiting_approval: "等待人工审批", executed: "已执行", rejected: "已驳回", stale: "方案已失效", blocked: "当前不可执行", failed: "执行失败" };
const actions = { set_inputs: "调整装置参数", start_pulse: "启动托卡马克脉冲", stop_pulse: "停止托卡马克脉冲", dispatch: "电网调度规划" };
const fuels = { dt: "D–T", dhe3: "D–³He" };
let catalog = [], tasks = [], selectedTask = null, selectedPlan = null, source = null;
let busy = false, readingDevice = false, listPending = false, deviceRequest = 0, detailRequest = 0;
let currentView = new URLSearchParams(location.search).get("view") || "live";
let preferredTask = new URLSearchParams(location.search).get("task");
let lastTaskKey = "";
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
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      let detail = typeof data?.detail === "string" ? data.detail : null;
      if (Array.isArray(data?.detail)) detail = data.detail.map(issue => `${issue.loc?.slice(1).join(".") || "输入"}：${issue.msg}`).join("；");
      throw new Error(detail || `请求未完成（HTTP ${response.status}），请检查服务状态。`);
    }
    if (data === null) throw new Error("服务未返回有效状态，请刷新后核对。");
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
  history.replaceState(null, "", url);
}
function selectedDevice() { return catalog.find(device => device.id === $("task-device").value); }
function chosenPlan() { return selectedTask?.plans.find(plan => plan.id === selectedPlan); }
function taskLabel(task) {
  const deviceName = task.baseline?.device?.name || task.device_id;
  return `${task.scope === "grid" ? "全电网" : deviceName || "装置"} · ${actions[task.action] || task.action}`;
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
    ["阶段", phases[frame.phase || frame.pulse?.phase] || frame.phase || "—"],
    ["工况版本", frame.revision == null ? "—" : `v${frame.revision}`],
    ["当前模型毛电功率", number(frame.outputs?.gross_electric_mwe, "MWe")],
    ["实际离子温度", number((frame.actual_inputs || frame.pulse?.actual_inputs || frame.inputs)?.ti, "keV")],
    ["保护锁定", frame.demo?.fault ? "已锁定" : "未锁定"],
  ]));
  block.append(node("p", "设定工况", "decision-help"), definitionList(inputPairs(frame.inputs)));
  return block;
}
function setControls() {
  const grid = $("task-scope").value === "grid";
  const device = selectedDevice();
  const parameters = !grid && $("task-action").value === "set_inputs";
  $("task-device-label").hidden = grid;
  $("task-action-label").hidden = grid;
  $("task-grid-notice").hidden = !grid;
  $("task-grid-label").hidden = !grid;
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
  $("task-reload-device").disabled = busy || readingDevice || grid || !device;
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
function renderPlans() {
  const task = selectedTask;
  $("task-empty").hidden = Boolean(task);
  $("task-recommendation").hidden = !task;
  $("task-recommendation").replaceChildren();
  if (task) $("task-recommendation").append(node("strong", `${taskLabel(task)} · ${statuses[task.status] || task.status}`), node("p", task.task_text), node("p", task.recommendation_reason || "暂无推荐方案。"));
  $("task-candidates").replaceChildren(...(task?.plans || []).map(plan => {
    const card = node("article", null, "decision-plan");
    card.classList.toggle("is-selected", plan.id === selectedPlan);
    const heading = node("div", null, "panel-heading");
    heading.append(node("h3", plan.name));
    if (plan.id === task.recommended_plan_id) heading.append(node("span", "推荐", "decision-tag"));
    card.append(heading, node("p", plan.description));
    if (plan.preview) {
      const power = node("p", number(plan.preview.gross_electric_mwe, "MWe"), "decision-output");
      power.append(node("small", "设定工况估算毛电功率")); card.append(power);
    }
    if (plan.inputs) card.append(definitionList(inputPairs(plan.inputs)));
    card.append(riskList(plan.risk_notes));
    const reason = node("p", plan.execution_reason || (plan.executable ? "批准时重新核对执行条件。" : "当前不可执行。"), "decision-help");
    card.append(reason);
    const pick = node("button", plan.id === selectedPlan ? "已选择此方案" : "选择此方案", "button");
    pick.type = "button"; pick.setAttribute("aria-pressed", String(plan.id === selectedPlan));
    pick.disabled = busy || !["awaiting_approval", "blocked"].includes(task.status);
    pick.addEventListener("click", () => { selectedPlan = plan.id; renderTask(); });
    card.append(pick); return card;
  }));
}
function renderExecution(execution) {
  $("task-execution-empty").hidden = Boolean(execution);
  const container = $("task-execution-result"); container.replaceChildren();
  if (!execution) return;
  container.append(node("p", execution.summary || "已收到执行回执。", "decision-help"));
  const before = execution.before, after = execution.after;
  if (!before || !after) return;
  const wrap = node("div", null, "decision-comparison");
  const table = node("table");
  table.append(node("caption", "执行接口返回的前后快照；脉冲出力仍随演示时钟变化。"));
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
    row.append(th, node("td", value), node("td", b[label])); body.append(row);
  }
  table.append(body); wrap.append(table); container.append(wrap);
}
function renderAudit(task) {
  $("task-audit-list").replaceChildren(...task.events.map(event => {
    const item = node("li"); const date = node("time", time(event.at));
    if (event.at) date.dateTime = event.at;
    item.append(date, node("strong", event.title), node("p", event.detail));
    if (event.snapshot?.device) {
      const details = node("details"); details.append(node("summary", "查看事件时模型快照"), snapshotNode(event.snapshot)); item.append(details);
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
    $("approval-task-meta").textContent = `创建于 ${time(task.created_at)} · 任务 ${task.id}`;
    $("approval-task-description").textContent = task.task_text;
    $("approval-task-status").textContent = statuses[task.status] || task.status;
    $("approval-task-status").dataset.state = task.status;
    const area = $("approval-selected-plan"); area.replaceChildren();
    const plan = chosenPlan();
    if (plan) {
      area.append(node("h3", `已选方案：${plan.name}`), node("p", plan.description, "decision-help"));
      if (plan.inputs) area.append(definitionList(inputPairs(plan.inputs)));
      if (plan.preview) area.append(node("p", `设定工况估算毛电功率：${number(plan.preview.gross_electric_mwe, "MWe")}`, "decision-help"));
      area.append(riskList(plan.risk_notes));
    } else area.append(node("p", "请选择一个候选方案。", "decision-help"));
    const baseline = node("details");
    baseline.append(node("summary", "查看方案生成时的参考状态"));
    if (task.scope === "device") baseline.append(snapshotNode(task.baseline));
    else {
      baseline.append(node("p", `目标净供电功率：${number(task.baseline.target_net_mw, "MW")}`, "decision-help"));
      for (const frame of task.baseline.devices || []) baseline.append(snapshotNode(frame));
    }
    area.append(baseline);
    const reasons = {
      stale: "方案生成后工况、运行阶段或保护状态发生变化，请返回任务页重新生成。",
      blocked: "当前任务未满足执行条件，请查看记录中的原因。",
      failed: "执行未成功，请先核对当前模型状态与事件记录，再决定下一步操作。",
      rejected: "任务已驳回，未执行所选方案。",
      executed: "已取得执行回执。请核对下方参数、模型输出和阶段。",
    };
    $("approval-execution-hint").textContent = task.scope === "grid" ? "电网调度执行接口未接通，此任务不能批准下发。" : reasons[task.status] || plan?.execution_reason || "批准时服务端会再次核对版本、阶段和保护状态；检查通过后执行所选装置操作。";
    renderExecution(task.execution); renderAudit(task);
    if (task.decision?.note && $("approval-note").value !== task.decision.note && task.status !== "awaiting_approval") $("approval-note").value = task.decision.note;
  }
  renderHistory(); setControls();
}
function renderHistory() {
  $("task-history-count").textContent = `${tasks.length} 条`;
  $("task-history-empty").hidden = tasks.length > 0;
  $("task-history-list").replaceChildren(...tasks.map(task => {
    const item = node("li"), button = node("button", null, "button");
    button.type = "button"; button.disabled = busy;
    if (task.id === selectedTask?.id) button.setAttribute("aria-current", "true");
    button.append(node("strong", taskLabel(task)), node("small", `${time(task.created_at)} · ${statuses[task.status] || task.status}`));
    button.addEventListener("click", () => chooseTask(task.id)); item.append(button); return item;
  }));
  $("approval-task-select").replaceChildren(...(tasks.length ? tasks.map(task => new Option(`${taskLabel(task)} · ${statuses[task.status] || task.status}`, task.id)) : [new Option("暂无任务", "")]));
  $("approval-task-select").value = selectedTask?.id || "";
}
function receiveTask(task, reset = false) {
  const changed = selectedTask?.id !== task.id;
  selectedTask = task;
  if (changed || reset || !task.plans.some(plan => plan.id === selectedPlan)) {
    selectedPlan = task.decision?.plan_id || task.recommended_plan_id || task.plans[0]?.id || null;
    $("approval-note").value = task.decision?.note || "";
  }
  const index = tasks.findIndex(entry => entry.id === task.id);
  if (index < 0) tasks.unshift(task); else tasks[index] = task;
  preferredTask = task.id; rememberTask(task.id); lastTaskKey = JSON.stringify(task); renderTask();
}
async function chooseTask(id) {
  if (busy || !id) return;
  const token = ++detailRequest;
  ++selectionVersion;
  try {
    const task = await request(`${api}/${encodeURIComponent(id)}`);
    if (token !== detailRequest) return;
    message(""); receiveTask(task, true);
  } catch (error) { if (token === detailRequest) message(error.message); }
}
async function refreshTasks(showError = true) {
  if (listPending || busy) return;
  listPending = true;
  const version = selectionVersion;
  try {
    const result = await request(api);
    if (busy || version !== selectionVersion) return;
    if (!Array.isArray(result.tasks)) throw new Error("任务列表格式不正确，无法读取审批记录。");
    tasks = result.tasks;
    const previousId = selectedTask?.id || preferredTask;
    const next = tasks.find(task => task.id === previousId) || (!previousId ? tasks[0] : null);
    if (next) {
      if (JSON.stringify(next) !== lastTaskKey || selectedTask?.id !== next.id) receiveTask(next);
      else { renderHistory(); setControls(); }
    } else {
      if (previousId && selectedTask) message("原任务已不在当前服务中，服务可能已重启。请重新生成任务或选择现有记录。");
      selectedTask = null; selectedPlan = null; lastTaskKey = ""; renderTask();
    }
  } catch (error) { if (showError || ["tasks", "approval"].includes(currentView)) message(error.message); }
  finally { listPending = false; }
}
async function generate(event) {
  event.preventDefault();
  if (busy || !$("task-form").reportValidity()) return;
  const grid = $("task-scope").value === "grid";
  const body = { scope: grid ? "grid" : "device", action: grid ? "dispatch" : $("task-action").value, task_text: $("task-text").value.trim() };
  if (!body.task_text) { message("请填写需求说明。"); return; }
  if (grid) body.target_net_mw = $("task-grid-target").valueAsNumber;
  else {
    if (!source || source.device.id !== $("task-device").value) { message("请先重新读取目标装置状态。"); return; }
    body.device_id = source.device.id;
    if (body.action === "set_inputs") body.target_inputs = { fuel: $("task-fuel").value, te: $("task-te").valueAsNumber, ti: $("task-ti").valueAsNumber, ne: $("task-ne").valueAsNumber };
  }
  busy = true; ++selectionVersion; message(""); setControls(); renderHistory();
  try {
    receiveTask(await request(api, { method: "POST", body: JSON.stringify(body) }), true);
    message(grid ? "电网规划草稿已保存，当前不可执行。" : "候选方案已生成，装置状态尚未改变。请比较方案后进入审批。", "success");
  } catch (error) { message(error.message); }
  finally { busy = false; renderTask(); }
}
async function decide(action) {
  const task = selectedTask, plan = chosenPlan();
  if (busy || !task || !["awaiting_approval", "blocked"].includes(task.status)) return;
  if (action === "approve" && (!plan?.executable || task.scope === "grid")) return;
  const body = { action, note: $("approval-note").value.trim() };
  if (action === "approve") body.plan_id = plan.id;
  busy = true; ++selectionVersion; message(""); setControls(); renderHistory();
  try {
    receiveTask(await request(`${api}/${encodeURIComponent(task.id)}/decision`, { method: "POST", body: JSON.stringify(body) }));
    message(action === "approve" ? "已取得执行回执，请核对下方前后快照。" : "任务已驳回，装置状态未被该决定修改。", "success");
  } catch (error) {
    message(error.message);
    try { receiveTask(await request(`${api}/${encodeURIComponent(task.id)}`)); } catch { /* Keep the last verified record and the original error. */ }
  } finally { busy = false; renderTask(); }
}
function exportTask() {
  if (!selectedTask) return;
  const data = { exported_at: new Date().toISOString(), notice: "AI Mission 模型演示任务与审批记录", task: selectedTask };
  const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
  const link = node("a"); link.href = url; link.download = `fas-ai-task-${selectedTask.id}.json`; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1500);
}
$("task-scope").addEventListener("change", setControls);
$("task-action").addEventListener("change", setControls);
$("task-device").addEventListener("change", () => {
  if (selectedDevice()?.type !== "tokamak") $("task-action").value = "set_inputs";
  readDevice();
});
$("task-reload-device").addEventListener("click", readDevice);
$("task-form").addEventListener("submit", generate);
$("task-open-approval").addEventListener("click", () => navigate("approval"));
$("approval-task-select").addEventListener("change", event => chooseTask(event.target.value));
$("decision-refresh").addEventListener("click", () => refreshTasks());
$("approval-refresh").addEventListener("click", () => refreshTasks());
$("task-approve").addEventListener("click", () => decide("approve"));
$("task-reject").addEventListener("click", () => decide("reject"));
$("task-export").addEventListener("click", exportTask);
window.addEventListener("fas:viewchange", event => { currentView = event.detail.view; if (["tasks", "approval"].includes(currentView)) refreshTasks(false); });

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
