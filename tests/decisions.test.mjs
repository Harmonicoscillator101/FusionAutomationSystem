// Run with node --test tests/decisions.test.mjs. All requests stay in memory.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { setImmediate as settle } from "node:timers/promises";

const html = readFileSync(new URL("../web/mission.html", import.meta.url), "utf8");
const api = "/api/ai-mission/tasks";
const task = id => ({
  id, task_text: `任务 ${id}`, scope: "device", action: "set_inputs",
  device_id: "frc-01", baseline: {}, events: [], status: "awaiting_approval",
  recommended_plan_id: "gradual",
  plans: [{ id: "gradual", name: "渐进调整", executable: true },
          { id: "target", name: "按目标调整", executable: true }],
});

// Only the element operations used by the decision form are needed.
class Element {
  value = "";
  children = [];
  dataset = {};
  classList = { toggle() {} };
  handlers = {};
  get options() { return this.children; }
  get textContent() { return this.children.map(item => item.textContent ?? item).join(""); }
  set textContent(value) { this.replaceChildren(String(value)); }
  setAttribute() {}
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  addEventListener(type, handler) { this.handlers[type] = handler; }
  fire(type = "click") { this.handlers[type]({ target: this, preventDefault() {} }); }
}

async function setup(t, tasks, query = "", device = null) {
  const elements = new Map(Array.from(html.matchAll(/\bid="([^"]+)"/g), m => [m[1], new Element()]));
  const get = id => elements.get(id);
  if (device) {
    get("task-device").value = device.id;
    get("task-scope").value = "device";
    get("task-action").value = "set_inputs";
  }
  const pending = [];
  const location = new URL("https://example.invalid/mission?view=approval" + query);
  const globals = {
    location, history: { replaceState(_, __, url) { location.href = url.href; } },
    window: new Element(), document: { getElementById: get, createElement: () => new Element() },
    Option: class { constructor(text, value) { this.text = text; this.value = value; } },
  };
  for (const [key, value] of Object.entries(globals)) {
    const old = Object.getOwnPropertyDescriptor(globalThis, key);
    t.after(() => old ? Object.defineProperty(globalThis, key, old) : delete globalThis[key]);
    globalThis[key] = value;
  }
  t.mock.method(globalThis, "setInterval", () => {});
  t.mock.method(globalThis, "setTimeout", () => {});
  t.mock.method(globalThis, "fetch", async (url, { body }) => {
    if (url === "/api/digital-twin/devices") return Response.json(device ? [device] : []);
    const { promise, resolve } = Promise.withResolvers();
    pending.push({ url, body: body && JSON.parse(body), resolve });
    return promise;
  });
  async function reply(url, data) {
    const index = pending.findIndex(request => request.url === url);
    assert.notEqual(index, -1, `Missing request for ${url}`);
    pending.splice(index, 1)[0].resolve(Response.json(data));
    await settle();
  }
  await import(`../web/static/mission/decisions.js?test=${encodeURIComponent(t.name)}`);
  await reply(api, { tasks });
  if (tasks.length) assert.equal(get("approval-task-description").textContent, tasks[0].task_text);
  return { get, pending, reply };
}

test("a device form sends its revision and approval submits only the selected plan", async t => {
  const device = { id: "frc-01", name: "场反位形 01", type: "frc", model: "solovev" };
  const { get, reply, pending } = await setup(t, [], "", device);
  const inputs = { te: 8, ti: 15, ne: 12, fuel: "dt" };
  const before = { device, inputs, revision: 3 };
  await reply("/api/digital-twin/devices/frc-01", before);
  const target = { ...inputs, ti: 25 };
  for (const key of ["te", "ti", "ne"]) get("task-" + key).valueAsNumber = target[key];
  get("task-text").value = "调整温度";
  get("task-form").reportValidity = () => true;
  get("task-form").fire("submit");
  assert.deepEqual(pending[0].body, {
    scope: "device", device_id: device.id, action: "set_inputs", expected_revision: 3,
    target_inputs: target, task_text: "调整温度",
  });
  const created = { ...task("C"), baseline: before, task_text: "调整温度" };
  await reply(api, created);
  get("task-candidates").children[1].children.at(-1).fire();
  get("task-approve").fire();
  get("task-approve").fire();
  assert.equal(pending.length, 1);
  const decision = { action: "approve", plan_id: "target", note: "" };
  assert.deepEqual(pending[0].body, decision);
  const after = { ...before, inputs: target, revision: 4 };
  await reply(api + "/C/decision", { ...created, status: "executed", decision, execution: { before, after } });
  assert.match(get("task-execution-result").textContent, /15 keV.*25 keV/);
  assert.equal(get("task-approve").disabled, true);
});

test("switching tasks locks decisions and an older list cannot restore the previous task", async t => {
  const a = task("A"), b = task("B");
  const { get, pending, reply } = await setup(t, [a, b]);
  assert.equal(get("task-approve").disabled, false);
  get("approval-refresh").fire();
  const picker = get("approval-task-select");
  picker.value = b.id;
  picker.fire("change");
  assert.equal(get("task-approve").disabled, true);
  assert.equal(get("task-reject").disabled, true);
  // Dispatch even while disabled to exercise the event handlers' own guards.
  get("task-approve").fire();
  get("task-reject").fire();
  assert.ok(!pending.some(request => request.body));
  await reply(`${api}/B`, b);
  await reply(api, { tasks: [a] });
  assert.equal(picker.value, b.id);
  assert.equal(get("approval-task-description").textContent, b.task_text);
  assert.equal(get("task-approve").disabled, false);
});

test("reloading restores a plan only for the task it belongs to", async t => {
  const a = task("A"), b = task("B");
  const { get, reply } = await setup(t, [a, b], "&task=A&plan=target");
  const selected = get("approval-selected-plan");
  assert.match(selected.textContent, /按目标调整/);
  const picker = get("approval-task-select");
  picker.value = b.id;
  picker.fire("change");
  await reply(`${api}/B`, b);
  assert.match(selected.textContent, /渐进调整/);
});

test("a remote approval replaces the local recommendation and draft note", async t => {
  const a = task("A");
  const { get, reply } = await setup(t, [a]);
  get("approval-note").value = "暂存";
  get("approval-refresh").fire();
  a.status = "executed";
  a.decision = { action: "approve", plan_id: "target", note: "已核对" };
  await reply(api, { tasks: [a] });
  assert.match(get("approval-selected-plan").textContent, /按目标调整/);
  assert.equal(get("approval-note").value, a.decision.note);
  assert.equal(get("task-approve").disabled, true);
  assert.equal(get("task-reject").disabled, true);
});

test("a grid draft only accepts a rejection of the whole task", async t => {
  const grid = {
    ...task("G"), scope: "grid", action: "dispatch", status: "blocked", device_id: null,
    baseline: { network: { totals: { station_count: 5, net_mw: 4 }, stations: [] }, target_net_mw: 6, delta_net_mw: 2 },
    plans: [{ id: "steady", name: "稳态供电", executable: false }], recommended_plan_id: null,
  };
  const { get, pending, reply } = await setup(t, [grid]);
  assert.equal(get("task-approve").disabled, true);
  assert.equal(get("task-reject").disabled, false);
  get("task-approve").fire();
  assert.equal(pending.length, 0);
  get("approval-note").value = "继续观察";
  get("task-reject").fire();
  const decision = { action: "reject", note: "继续观察" };
  assert.deepEqual(pending[0].body, decision);
  await reply(`${api}/G/decision`, { ...grid, status: "rejected", decision });
  assert.equal(get("approval-task-status").dataset.state, "rejected");
  assert.equal(get("task-reject").disabled, true);
});

test("late station data cannot overwrite the newly selected network", async t => {
  const { get, reply } = await setup(t, [task("A")]);
  const snapshot = count => ({ network: {
    totals: { station_count: count, device_count: 4, net_mw: 4 },
    stations: Array.from({ length: count }, (_, i) => ({ name: `电站 #${i + 1}` })),
  } });
  get("task-grid-target").valueAsNumber = 6;
  get("task-stations").value = "5";
  get("task-scope").value = "grid";
  get("task-scope").fire("change");
  get("task-stations").value = "10";
  get("task-stations").fire("change");
  await reply("/api/network?stations=10", snapshot(10));
  await reply("/api/network?stations=5", snapshot(5));
  assert.match(get("task-grid-state").textContent, /电站 #10/);
  assert.equal(get("task-device-reference").hidden, true);
});
