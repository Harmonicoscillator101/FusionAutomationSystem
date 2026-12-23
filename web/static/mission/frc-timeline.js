import { canvasFrame, path } from "../tokamak/section.js";

const markerStages = {
  detected: "越限", escalated: "升级", protected: "保护", dispatch: "补供调度",
  complete: "脉冲结束", decision: "人工决策", cleared: "解除预警", resume: "恢复检查",
};
const sampleStages = new Set(["detected", "escalated", "protected", "sample", "complete"]);

export function mountFrcTimeline() {
  const panel = document.getElementById("frc-replay-timeline");
  const canvas = document.getElementById("frc-replay-chart");
  const full = document.getElementById("frc-replay-full");
  const caption = document.getElementById("frc-replay-caption");
  let timeline;

  function draw() {
    if (!timeline || panel.hidden) return;
    const { events, selected, first } = timeline;
    const origin = first.time_seconds;
    const lastSample = events.findLast(event => sampleStages.has(event.operation?.stage));
    const end = full.checked ? events.at(-1).time_seconds : lastSample.time_seconds;
    const shown = events.filter(event => event.time_seconds >= origin && event.time_seconds <= end);
    const { context, width, height } = canvasFrame(canvas);
    if (width < 100 || !height) return;
    const colors = getComputedStyle(canvas);
    const color = key => colors.getPropertyValue(key).trim();
    const left = 54;
    const right = width - 14;
    const span = Math.max(1, end - origin);
    const x = time => left + (time - origin) / span * (right - left);
    const threshold = first.operation.signal.threshold.protection;
    const measured = shown.filter(event => sampleStages.has(event.operation?.stage));
    const signals = measured.filter(event => Number.isFinite(event.operation?.signal?.value));
    const measuredSignals = signals.filter(event => event.operation.signal.source !== "injected");
    const injectedSignals = signals.filter(event => event.operation.signal.source === "injected");
    const powers = measured.filter(event => Number.isFinite(event.snapshot?.net_electric_mwe));
    const signalMax = Math.max(threshold, ...signals.map(event => event.operation.signal.value)) * 1.08;
    const powerMax = Math.max(.001, ...powers.map(event => event.snapshot.net_electric_mwe)) * 1.08;
    const middle = height / 2;
    const bottom = height - 32;
    const signalY = value => middle - 15 - value / signalMax * (middle - 42);
    const powerY = value => bottom - value / powerMax * (bottom - middle - 24);

    function stroke(points, strokeColor, dash = []) {
      if (points.length < 2) return;
      context.strokeStyle = strokeColor;
      context.setLineDash(dash);
      path(context, points, false);
      context.stroke();
      context.setLineDash([]);
    }

    context.font = "12px system-ui";
    context.fillStyle = color("--muted");
    context.fillText("风险信号", left, 16);
    context.fillText("净出力（MW）", left, middle + 5);
    context.fillText("0", 22, middle - 12);
    context.fillText("0", 22, bottom + 3);
    context.fillText(powerMax.toPrecision(2), 5, middle + 26);
    context.fillText(threshold.toFixed(2), 5, signalY(threshold) + 4);
    stroke([[left, middle - 15], [right, middle - 15]], color("--line-2"));
    stroke([[left, bottom], [right, bottom]], color("--line-2"));
    stroke([[left, signalY(threshold)], [right, signalY(threshold)]], color("--accent"), [4, 4]);
    const markers = shown.filter(item => markerStages[item.operation?.stage]);
    for (const event of markers) {
      stroke([[x(event.time_seconds), 21], [x(event.time_seconds), bottom]], color("--line-2"), [2, 3]);
    }
    if (selected.time_seconds >= origin && selected.time_seconds <= end) {
      stroke([[x(selected.time_seconds), 21], [x(selected.time_seconds), bottom]], color("--ink"));
    }
    for (const [samples, value, y, seriesColor] of [
      [measuredSignals, event => event.operation.signal.value, signalY, color("--accent")],
      [injectedSignals, event => event.operation.signal.value, signalY, color("--amber")],
      [powers, event => event.snapshot.net_electric_mwe, powerY, color("--good")],
    ]) {
      const points = samples.map(event => [x(event.time_seconds), y(value(event))]);
      stroke(points, seriesColor);
      context.fillStyle = seriesColor;
      for (const [pointX, pointY] of points) {
        context.beginPath();
        context.arc(pointX, pointY, 2.5, 0, Math.PI * 2);
        context.fill();
      }
    }
    context.fillStyle = color("--muted");
    context.fillText("0", left, height - 10);
    context.textAlign = "right";
    context.fillText(`+${span.toFixed(1)} 演示秒`, right, height - 10);
    context.textAlign = "left";
    const labels = markers.map(event => `+${(event.time_seconds - origin).toFixed(1)} 秒 ${markerStages[event.operation.stage]}`);
    const legend = [
      measuredSignals.length && "红色实际信号", injectedSignals.length && "琥珀色模拟信号",
      "虚线保护阈值", "绿色净出力",
    ].filter(Boolean);
    caption.textContent = [...legend, ...labels].join(" · ");
  }

  full.addEventListener("change", draw);
  new ResizeObserver(draw).observe(canvas);
  return (events, selected) => {
    const first = events.find(event => event.operation?.stage === "detected" && event.snapshot?.frc_pulse);
    panel.hidden = !first;
    if (!first) {
      timeline = null;
      return;
    }
    if (timeline?.first.event_id !== first.event_id) full.checked = false;
    if (["decision", "resume"].includes(selected.operation?.stage)) full.checked = true;
    timeline = { events, selected, first };
    draw();
  };
}
