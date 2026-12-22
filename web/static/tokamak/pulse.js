import { fuels } from "./model.js";
import { canvasFrame, path } from "./section.js";

const element = id => document.getElementById(id);
const phases = {
  idle: "待机",
  ramp_up: "升温增密",
  flat_top: "平顶",
  ramp_down: "降功率",
  cooldown: "冷却间隔",
  complete: "脉冲完成",
};

const reading = value => value === 0 ? "0" : Number(value.toPrecision(3)).toString();

function drawPowerHistory(canvas, pulse) {
  const { context: ctx, width, height } = canvasFrame(canvas);
  const left = 67;
  const right = width - 48;
  const top = 25;
  const bottom = height - 32;
  const peak = Math.max(0, ...pulse.power_history.map(([, power]) => power));
  const order = peak ? 10 ** Math.floor(Math.log10(peak)) : 1;
  const limit = peak ? Math.ceil(peak / order) * order : 1;
  const project = ([time, power]) => [
    left + (right - left) * time / pulse.duration_seconds,
    bottom - (bottom - top) * power / limit,
  ];

  ctx.font = "12px system-ui";
  const colors = getComputedStyle(canvas);
  ctx.fillStyle = colors.getPropertyValue("--muted").trim();
  ctx.lineWidth = 1;
  ctx.strokeStyle = colors.getPropertyValue("--line").trim();
  ctx.textAlign = "right";
  for (let i = 0; i <= 4; i++) {
    const value = limit * i / 4;
    const [, y] = project([0, value]);
    path(ctx, [[left, y], [right, y]], false);
    ctx.stroke();
    ctx.fillText(reading(value), left - 8, y + 4);
  }
  ctx.textAlign = "center";
  const maxSecond = Math.ceil(pulse.duration_seconds);
  const tickStep = Math.ceil(maxSecond / 25) * 5;
  for (let t = 0; t <= pulse.duration_seconds; t += tickStep) {
    const [x] = project([t, 0]);
    path(ctx, [[x, top], [x, bottom]], false);
    ctx.stroke();
    ctx.fillText(String(t), x, bottom + 18);
  }
  ctx.textAlign = "left";
  ctx.fillText("MWe", left, top - 8);
  ctx.textAlign = "right";
  ctx.fillText("演示秒", width - 8, bottom + 18);

  if (pulse.power_history.length) {
    const points = pulse.power_history.map(project);
    path(ctx, points, false);
    ctx.strokeStyle = colors.getPropertyValue("--accent").trim();
    ctx.lineWidth = 2;
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(...points.at(-1), 3.5, 0, 2 * Math.PI);
    ctx.fillStyle = colors.getPropertyValue("--accent").trim();
    ctx.fill();
  }
}

export function mountPulse(command) {
  const canvas = element("pulse-history");
  const start = element("pulse-start");
  const stop = element("pulse-stop");
  let pulse;
  element("pulse-panel").hidden = false;
  for (const [button, action] of [[start, "start"], [stop, "stop"]]) {
    button.addEventListener("click", () => {
      start.disabled = true;
      stop.disabled = true;
      command(action);
    });
  }
  const resize = new ResizeObserver(() => {
    if (pulse) drawPowerHistory(canvas, pulse);
  });
  resize.observe(canvas);

  return state => {
    pulse = state.pulse;
    const actual = pulse.actual_inputs;
    start.disabled = !pulse.can_start;
    stop.disabled = !pulse.can_stop;
    element("pulse-phase").textContent = phases[pulse.phase];
    element("pulse-time").textContent = pulse.phase_remaining_seconds > 0
      ? `${pulse.elapsed_seconds.toFixed(1)} 演示秒 · 本阶段余 ${Math.ceil(pulse.phase_remaining_seconds)} 秒`
      : `${pulse.elapsed_seconds.toFixed(1)} 演示秒`;
    element("pulse-power").textContent = `${reading(state.outputs.gross_electric_mwe)} MWe`;
    element("pulse-energy").textContent = `${reading(pulse.gross_energy_mwh * 1000)} kWh`;
    element("pulse-condition").textContent = actual.te === null
      ? "无等离子体"
      : `${fuels[actual.fuel].name} · Tₑ ${reading(actual.te)} keV · Tᵢ ${reading(actual.ti)} keV · nₑ ${reading(actual.ne)} × 10¹⁹ m⁻³`;
    canvas.setAttribute("aria-label",
      `脉冲毛电功率曲线，${phases[pulse.phase]}，当前毛电功率 ${element("pulse-power").textContent}，累计 ${element("pulse-energy").textContent}`);
    drawPowerHistory(canvas, pulse);
  };
}
