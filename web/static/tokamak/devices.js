import { mountDevice } from "./view.js";

const element = id => document.getElementById(id);
const catalogApi = "/api/digital-twin/devices";
const typeApi = "/api/digital-twin/device-types";
const geometry = {
  mast: "MAST 静态平衡几何",
  w7x: "DESC 静态平衡几何",
  solovev: "Solov’ev 静态解析平衡",
};

async function getJson(url, options) {
  const response = await fetch(url, { cache: "no-store", ...options });
  if (!response.ok) {
    let message = `请求失败（HTTP ${response.status}）。`;
    if (response.status === 422) message = "输入超出允许范围。";
    if (response.status === 409) {
      if (url.endsWith("/inputs")) message = "等离子体脉冲结束后才能切换燃料。";
      if (url.endsWith("/pulse/start")) message = "当前脉冲或冷却尚未结束。";
      if (url.endsWith("/pulse/stop")) message = "当前阶段无法提前结束脉冲。";
    }
    if (response.status === 503 && options?.method === "DELETE") message = "暂时无法保存装置目录，请重试。";
    throw Object.assign(new Error(message), { status: response.status });
  }
  if (response.status === 204) return;
  return response.json();
}

function connectState(endpoint, initial, render) {
  let latest = initial;
  const pending = [];
  let writing = false;
  let writeCount = 0;
  let connectionLost = false;

  function showStatus(message, destination = initial.pulse ? "pulse-status" : "sync-status") {
    for (const id of ["sync-status", "pulse-status"]) {
      const status = element(id);
      status.textContent = id === destination ? message : "";
      status.hidden = !status.textContent;
    }
  }

  async function poll() {
    try {
      if (!writing && !document.hidden) {
        const count = writeCount;
        const incoming = await getJson(endpoint);
        if (count === writeCount && !writing) {
          if (connectionLost) {
            connectionLost = false;
            showStatus("");
          }
          if (incoming.revision !== latest.revision || incoming.updated_at !== latest.updated_at ||
              incoming.pulse?.elapsed_seconds !== latest.pulse?.elapsed_seconds ||
              incoming.frc_pulse?.elapsed_ms !== latest.frc_pulse?.elapsed_ms) {
            latest = incoming;
            render(latest);
          }
        }
      }
    } catch (error) {
      if (error.status === 404) {
        window.location.replace("/digital-twin");
        return;
      }
      if (!writing) {
        connectionLost = true;
        showStatus("暂时无法同步装置状态，正在重试。");
      }
    } finally {
      const evolving = latest.frc_pulse || ["ramp_up", "flat_top", "ramp_down"].includes(latest.pulse?.phase);
      window.setTimeout(poll, evolving ? 500 : 1000);
    }
  }
  window.setTimeout(poll, 1000);

  async function flush() {
    if (writing) return;
    writing = true;
    writeCount++;
    let error = "";
    let errorTarget;
    try {
      while (pending.length) {
        const { suffix, method, changes } = pending.shift();
        try {
          latest = await getJson(`${endpoint}${suffix}`, {
            method,
            ...(changes && { headers: { "Content-Type": "application/json" }, body: JSON.stringify(changes) }),
          });
          connectionLost = false;
          error = "";
        } catch (failure) {
          error = failure.message;
          errorTarget = method === "PATCH" ? "sync-status" : "pulse-status";
        }
      }
      render(latest);
      showStatus(error, errorTarget);
    } finally {
      writing = false;
    }
  }

  return {
    update(changes) {
      if (pending.at(-1)?.method === "PATCH") Object.assign(pending.at(-1).changes, changes);
      else pending.push({ suffix: "/inputs", method: "PATCH", changes });
      return flush();
    },
    command(action) {
      pending.push({ suffix: `/pulse/${action}`, method: "POST" });
      return flush();
    },
  };
}

function addDeviceLink(device, selectedId) {
  const item = document.createElement("li");
  const link = document.createElement("a");
  link.className = "device-link";
  link.href = `/digital-twin/${device.id}`;
  if (device.id === selectedId) link.setAttribute("aria-current", "page");
  const name = document.createElement("strong");
  name.textContent = device.name;
  const description = document.createElement("small");
  description.textContent = device.description;
  link.append(name, description);
  item.append(link);
  element("device-list").append(item);
}

function connectDirectory(devices, selectedId) {
  const list = element("device-list");
  const catalogKey = items => items.map(device => device.id).join("/");
  let latest = catalogKey(devices);
  devices.forEach(device => addDeviceLink(device, selectedId));

  async function poll() {
    try {
      if (!document.hidden) {
        const devices = await getJson(catalogApi);
        if (selectedId && !devices.some(device => device.id === selectedId)) {
          window.location.replace("/digital-twin");
          return;
        }
        const key = catalogKey(devices);
        if (key !== latest) {
          latest = key;
          list.replaceChildren();
          devices.forEach(device => addDeviceLink(device, selectedId));
        }
      }
    } catch {
      // Keep the last directory visible until the next successful refresh.
    }
    window.setTimeout(poll, 1000);
  }
  window.setTimeout(poll, 1000);
}

function mountDeleteButton(device) {
  if (!device.removable) return;
  const button = element("delete-device");
  const status = element("delete-status");
  button.hidden = false;
  button.addEventListener("click", async () => {
    if (!window.confirm(`删除「${device.name}」？装置将从目录、AI Mission 和供电图移除。`)) return;
    button.disabled = true;
    status.hidden = true;
    try {
      await getJson(device.state_url, { method: "DELETE" });
      window.location.replace("/digital-twin");
    } catch (error) {
      if (error.status === 404) {
        window.location.replace("/digital-twin");
        return;
      }
      status.textContent = error.message;
      status.hidden = false;
      button.disabled = false;
    }
  });
}

function mountDeviceForm() {
  const details = element("create-device");
  const form = element("create-device-form");
  const select = element("create-type");
  const submit = element("create-submit");
  const status = element("create-status");
  const numericFields = ["te", "ti", "ne"];
  let types;
  let busy = false;

  function showStatus(message) {
    status.textContent = message;
    status.hidden = !message;
  }

  function showPreset() {
    const type = types.find(item => item.type === select.value);
    element("create-fuel").options[0].textContent = `使用预设（${type.defaults.fuel === "dt" ? "D–T" : "D–³He"}）`;
    for (const key of numericFields) {
      const input = form.elements.namedItem(key);
      input.min = type.parameters[key].minimum;
      input.max = type.parameters[key].maximum;
      input.placeholder = type.defaults[key];
    }
    element("create-preset").textContent = `${type.description}。燃料和数值留空时采用该类型预设。`;
  }

  details.addEventListener("toggle", async () => {
    if (!details.open || types || busy) return;
    busy = true;
    showStatus("正在读取装置预设。");
    try {
      types = await getJson(typeApi);
      select.replaceChildren(...types.map(type => new Option(type.label, type.type)));
      showPreset();
      showStatus("");
      submit.disabled = false;
    } catch (error) {
      showStatus(`${error.message} 收起后重新打开可重试。`);
    } finally {
      busy = false;
    }
  });
  select.addEventListener("change", showPreset);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (busy || !types) return;
    const values = new FormData(form);
    const inputs = {};
    if (values.get("fuel")) inputs.fuel = values.get("fuel");
    for (const key of numericFields) {
      const input = form.elements.namedItem(key);
      if (input.value !== "") inputs[key] = input.valueAsNumber;
    }
    const name = values.get("name").trim();
    busy = true;
    submit.disabled = true;
    showStatus("正在创建装置。");
    try {
      const created = await getJson(catalogApi, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ type: select.value, ...(name && { name }), inputs }),
      });
      window.location.assign(`/digital-twin/${created.device.id}`);
    } catch (error) {
      showStatus(error.message);
      busy = false;
      submit.disabled = false;
    }
  });
  details.hidden = false;
}

async function start() {
  const devices = await getJson(catalogApi);
  const selectedId = window.location.pathname.split("/").filter(Boolean)[1];
  connectDirectory(devices, selectedId);
  element("device-directory").hidden = false;
  mountDeviceForm();
  if (!selectedId) {
    element("page-status").hidden = true;
    return;
  }

  const selected = devices.find(device => device.id === selectedId);
  if (!selected) {
    window.location.replace("/digital-twin");
    return;
  }
  element("page-title").textContent = selected.name;
  document.title = `${selected.name} · FAS`;
  element("device-description").textContent = selected.description;
  element("device-intro").hidden = false;
  mountDeleteButton(selected);
  if (selected.model === null) {
    element("pending-model").hidden = false;
  } else {
    const model = geometry[selected.model];
    if (!model || !selected.geometry_url) throw new Error("当前装置缺少视图配置。");
    const endpoint = selected.state_url;
    const [data, initial] = await Promise.all([
      getJson(selected.geometry_url),
      getJson(endpoint),
    ]);
    element("device-description").textContent = `${selected.description} · ${model}`;
    element("device-state-link").href = endpoint;
    element("device-stream-link").href = selected.stream_url;
    element("device-agent-link").href = `/mission?device=${encodeURIComponent(selected.id)}`;
    element("device-interface").hidden = false;
    const controls = connectState(endpoint, initial, state => render(state));
    const render = mountDevice(data, initial, controls);
  }
  element("page-status").hidden = true;
}

start().catch(error => {
  if (error.status === 404 && window.location.pathname !== "/digital-twin") {
    window.location.replace("/digital-twin");
    return;
  }
  element("page-status").textContent = `装置加载失败。${error.message} 请刷新重试。`;
  console.error(error);
});
