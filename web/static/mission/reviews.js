import { postOperation, readReviews } from "../operations.js";

const states = { analyzing: "分析中", pending: "待决策", decided: "已决定", rejected: "已驳回", superseded: "已被新需求替代" };
const sources = { mock: "Mock", model: "DeepSeek", fallback: "Mock 回退" };
const pending = review => ["analyzing", "pending"].includes(review.status);
const mw = value => `${Number(value).toFixed(3)} MW`;

export function mountReviews({ openReplay }) {
  const element = id => document.getElementById(id);
  const list = element("decision-list");
  const status = element("decision-status");
  const history = document.createElement("details");
  history.className = "decision-history";
  const historyTitle = document.createElement("summary");
  history.append(historyTitle);
  const container = document.createElement("div");
  list.append(container, history);
  const focusId = new URLSearchParams(location.search).get("event");
  let snapshot = null;
  let signature = "";
  let busy = false;

  function card(review) {
    const section = document.createElement("article");
    section.className = "decision-card";
    section.dataset.status = review.status;
    section.dataset.focused = String(focusId === review.event_id);
    const title = document.createElement("h3");
    title.textContent = review.title;
    const meta = document.createElement("small");
    meta.textContent = [states[review.status], sources[review.source], review.event_id].filter(Boolean).join(" · ");
    section.append(title, meta);
    const lines = [];
    const evidence = review.evidence;
    if (evidence.local_protection) lines.push("本地保护已执行。电力库存按当前缺口补供。");
    if (evidence.signal) {
      const { risk_id, value, threshold } = evidence.signal;
      lines.push(`${risk_id} = ${value} · 预警阈值 ${threshold.warning} · 保护阈值 ${threshold.protection}`);
    }
    if (review.kind === "demand") lines.push(`城市需求 ${mw(evidence.previous_mw)} → ${mw(evidence.demand_mw)}`);
    if (evidence.frc_pulse) lines.push(`信号时刻 ${evidence.frc_pulse.elapsed_ms.toFixed(1)} 仿真 ms · 装置净出力 ${mw(evidence.net_before_mw)}`);
    if (review.pulse_result) lines.push(`结束时刻 ${review.pulse_result.duration_ms.toFixed(1)} 仿真 ms · 净出力 ${mw(review.pulse_result.net_after_mw)}`);
    if (review.reason) lines.push(review.reason);
    if (review.fallback_reason) lines.push(review.fallback_reason);
    const approved = review.options.find(option => option.id === review.selected_action);
    if (approved) lines.push(approved.label);
    for (const text of lines) {
      const paragraph = document.createElement("p");
      paragraph.textContent = text;
      section.append(paragraph);
    }
    const actions = document.createElement("div");
    actions.className = "decision-actions";
    if (review.status === "pending" && snapshot.active) {
      for (const option of review.options) {
        const button = document.createElement("button");
        button.type = "button";
        const recommended = option.id === review.recommended_action;
        button.className = recommended ? "button button-accent" : "button";
        button.textContent = recommended ? `批准建议 · ${option.label}` : option.label;
        button.disabled = busy;
        button.addEventListener("click", () => decide(review, option));
        actions.append(button);
      }
    }
    if (review.device_id && review.kind === "instability") {
      const replay = document.createElement("button");
      replay.className = "button";
      replay.textContent = "回放事件";
      replay.addEventListener("click", () => openReplay(review));
      actions.append(replay);
    }
    if (actions.childElementCount) section.append(actions);
    return section;
  }

  function render() {
    const key = JSON.stringify([snapshot.active, busy, snapshot.reviews]);
    if (key === signature) return;
    signature = key;
    const work = snapshot.active ? snapshot.reviews.filter(pending) : [];
    const done = snapshot.reviews.filter(review => !work.includes(review)).reverse();
    element("decision-count").textContent = work.length ? `${work.length} 项` : "";
    const empty = document.createElement("p");
    empty.className = "ai-note";
    empty.textContent = "当前没有待审方案。";
    container.replaceChildren(...(work.length ? work.map(card) : [empty]));
    historyTitle.textContent = `本轮历史（${done.length}）`;
    history.hidden = !done.length;
    if (done.some(review => review.event_id === focusId)) history.open = true;
    history.replaceChildren(historyTitle, ...done.map(card));
  }

  async function refresh() {
    try {
      snapshot = await readReviews();
      render();
    } catch (error) {
      status.textContent = error.message;
    }
  }

  async function decide(review, option) {
    if (busy) return;
    busy = true;
    render();
    try {
      await postOperation(`/api/demo/${snapshot.run_id}/reviews/${review.event_id}`, { action: option.id });
      status.textContent = `已记录决策 · ${option.label}`;
    } catch (error) {
      status.textContent = error.message;
    } finally {
      busy = false;
      await refresh();
    }
  }

  async function poll() {
    await refresh();
    window.setTimeout(poll, 1000);
  }
  poll();
  return refresh;
}
