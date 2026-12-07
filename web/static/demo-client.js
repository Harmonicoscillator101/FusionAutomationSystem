async function request(url, method = "GET", body) {
  const response = await fetch(url, { method, cache: "no-store",
    ...(body !== undefined && { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }) });
  if (!response.ok) {
    const { detail } = await response.json();
    throw new Error(typeof detail === "string" ? detail : response.status === 422 ? "请求参数无效。" : "演示服务暂不可用。");
  }
  return response.json();
}

export function connectDemo({ controls, render, status, readUrl = "/api/demo",
  commandUrl = (action, snapshot) => action === "start" ? "/api/demo/start" : `/api/demo/${snapshot.run_id}/${action}`,
  commandBody }) {
  let snapshot;
  let busy = false;
  let revision = 0;
  let disconnected = false;

  function showError(message = "") {
    status.textContent = message;
    status.hidden = !message;
  }

  async function poll() {
    if (!busy && !document.hidden) {
      const version = revision;
      try {
        const reading = await request(readUrl);
        if (version === revision) {
          snapshot = reading;
          if (disconnected) showError();
          disconnected = false;
          render(snapshot, busy);
        }
      } catch {
        if (version === revision) {
          disconnected = true;
          if (snapshot) render(snapshot, true);
          showError("暂时无法读取演示状态，正在重试。");
        }
      }
    }
    window.setTimeout(poll, 500);
  }

  for (const [action, button] of Object.entries(controls)) {
    button.addEventListener("click", async () => {
      if (!snapshot || busy || disconnected) return;
      busy = true;
      revision++;
      const path = commandUrl(action, snapshot);
      render(snapshot, busy);
      try {
        snapshot = await request(path, "POST", commandBody?.(action));
        showError();
      } catch (failure) {
        showError(failure.message);
      } finally {
        busy = false;
        render(snapshot, busy);
      }
    });
  }

  poll();
}
