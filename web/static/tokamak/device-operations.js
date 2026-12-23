import { phases } from "../device-phases.js";
import { demoDeviceUrl, postOperation } from "../operations.js";

const element = id => document.getElementById(id);
const activePhases = new Set(["flat_top", "steady", "frc_compression", "frc_sustain"]);

export function mountOperations(initial) {
  const panel = element("device-operations");
  const types = element("instability-type");
  const severity = element("instability-severity");
  const inject = element("inject-instability");
  const mode = element("frc-mode");
  const status = element("device-operation-status");
  const link = element("device-review-link");
  const review = element("device-review-request");
  const isFrc = initial.device.type === "frc";
  const risks = [...initial.risks];
  if (isFrc) risks.sort((left, right) => Number(right.risk_id === "translation_tilt") - Number(left.risk_id === "translation_tilt"));
  types.replaceChildren(...risks.map(risk => new Option(risk.label, risk.risk_id)));
  element("frc-mode-control").hidden = !isFrc;
  panel.hidden = false;
  let state = initial;
  let busy = false;

  function render(next) {
    state = next;
    const pulse = state.frc_pulse;
    const running = Boolean(state.demo?.run_id);
    const available = running && !busy && !state.held && !state.instability;
    const requiresPulse = types.value === "translation_tilt" && state.frc_mode !== "pulse";
    types.disabled = severity.disabled = !available;
    inject.disabled = !available || !activePhases.has(state.phase) || requiresPulse;
    mode.disabled = !available;
    mode.value = state.frc_mode || "steady";
    element("device-operation-phase").textContent = phases[state.phase];
    element("device-operation-hint").textContent = !running ? "请先从总览启动全系统演示。" :
      state.held ? "装置已暂停。请在 AI Mission 查看处置方案。" :
      state.instability ? "本工况已有异常事件，请查看方案。" :
      requiresPulse ? "倾斜失稳可在 FRC 压缩或短时维持阶段注入。" :
      !activePhases.has(state.phase) ? "等待进入可注入阶段。" : "";
    element("frc-pulse-status").hidden = !pulse;
    if (pulse) {
      for (const item of panel.querySelectorAll("[data-phase]")) {
        if (item.dataset.phase === pulse.phase) item.setAttribute("aria-current", "step");
        else item.removeAttribute("aria-current");
      }
      const { te, ti, ne } = pulse.actual_inputs;
      element("frc-pulse-reading").textContent =
        `${pulse.elapsed_ms.toFixed(1)} / ${pulse.duration_ms.toFixed(1)} 仿真 ms · 1 演示秒 = ${pulse.ms_per_demo_second} 仿真 ms · ` +
        `Tₑ ${te.toFixed(2)} keV · Tᵢ ${ti.toFixed(2)} keV · nₑ ${ne.toFixed(2)} × 10¹⁹ m⁻³ · 净出力 ${state.outputs.net_electric_mwe.toFixed(4)} MW`;
    }
    const eventId = state.instability?.event_id;
    link.hidden = !eventId;
    review.hidden = !running || (!state.held && !eventId);
    review.disabled = busy;
    if (eventId) link.href = `/mission?device=${encodeURIComponent(state.device.id)}&event=${eventId}#mission-decisions`;
  }

  async function submit(action, body) {
    busy = true;
    const runId = state.demo.run_id;
    render(state);
    status.textContent = "";
    try {
      const result = await postOperation(demoDeviceUrl(runId, state.device.id, action), body);
      if (action === "analysis") {
        window.location.href = `/mission?device=${encodeURIComponent(state.device.id)}&event=${result.event_id}#mission-decisions`;
        return;
      }
      status.textContent = action === "instabilities" ? "检测到异常，已提交 Agent 分析。" : "已切换工况。";
    } catch (error) {
      status.textContent = error.message;
    } finally {
      busy = false;
      render(state);
    }
  }

  types.addEventListener("change", () => render(state));
  inject.addEventListener("click", () => submit("instabilities", { risk_id: types.value, severity: severity.value }));
  mode.addEventListener("change", () => submit("frc-mode", { mode: mode.value }));
  review.addEventListener("click", () => submit("analysis", {}));
  return render;
}
