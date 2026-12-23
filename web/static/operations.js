export function aiProviderLabel(provider) {
  return ({ openai: "OpenAI", deepseek: "DeepSeek" })[provider?.toLowerCase()] ?? provider ?? "";
}

export async function postOperation(url, body) {
  const response = await fetch(url, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "请求未成功，请检查输入。");
  return data;
}

export function demoDeviceUrl(runId, deviceId, action) {
  return `/api/demo/${encodeURIComponent(runId)}/devices/${encodeURIComponent(deviceId)}/${action}`;
}

export async function readReviews() {
  const response = await fetch("/api/demo/reviews", { cache: "no-store" });
  if (!response.ok) throw new Error("暂时无法读取决策队列。");
  return response.json();
}

const notice = typeof document !== "undefined" && document.getElementById("decision-notice");
if (notice) {
  async function refreshNotice() {
    try {
      const data = await readReviews();
      const pending = data.active ? data.reviews.filter(item => item.status === "pending" || item.status === "analyzing") : [];
      const latest = pending.at(-1);
      notice.hidden = !latest;
      if (latest) {
        const link = notice.querySelector("a");
        const message = `${pending.length} 项待处理 · ${latest.title} · 前往 AI Mission`;
        if (link.textContent !== message) link.textContent = message;
        link.href = `/mission?event=${encodeURIComponent(latest.event_id)}#mission-decisions`;
      }
    } catch {
      // Keep the last known notice until the next poll.
    } finally {
      window.setTimeout(refreshNotice, 1000);
    }
  }
  refreshNotice();
}
