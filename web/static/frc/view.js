import { layers } from "../tokamak/model.js";
import { drawAxisymmetricOrbit } from "../tokamak/orbit.js";
import { canvasFrame, drawAxes, drawBands, drawMagneticPoints } from "../tokamak/section.js";

const turn = 2 * Math.PI;
const reflect = ([r, z]) => [-r, z];

function circle(radius) {
  return Array.from({ length: 120 }, (_, index) => {
    const angle = turn * index / 120;
    return [radius * Math.cos(angle), radius * Math.sin(angle)];
  });
}

function axialArrow(ctx, project, radius, length, direction, color) {
  const [tailX, y] = project([radius, -length * direction]);
  const [tipX] = project([radius, length * direction]);
  ctx.beginPath();
  ctx.moveTo(tailX, y);
  ctx.lineTo(tipX, y);
  ctx.lineTo(tipX - 5 * direction, y - 3);
  ctx.moveTo(tipX, y);
  ctx.lineTo(tipX - 5 * direction, y + 3);
  ctx.lineWidth = 2;
  ctx.strokeStyle = color;
  ctx.stroke();
}

export function createFrcView(data) {
  const radius = data.separatrixRadiusM;
  const halfLength = data.halfLengthM;
  const fluxSurfaces = [{ flux: 1, points: data.boundary }, ...data.surfaces.toReversed()];
  const fullBoundary = data.boundary.concat(data.boundary.slice(1, -1).toReversed().map(reflect));
  const longitudinalBands = fluxSurfaces.map(({ flux, points }) => ({
    flux,
    curves: flux === 1 ? [fullBoundary] : [points, points.map(reflect)],
  }));

  function radiiAt(surface, height) {
    // The two roots in u = (R/Rs)² give the edges of each circular annulus.
    const a = 1 - (height / halfLength) ** 2;
    const discriminant = a ** 2 - (1 - surface.flux);
    if (a <= 0 || discriminant <= 0) return [];
    const outerU = (a + Math.sqrt(discriminant)) / 2;
    const outer = radius * Math.sqrt(outerU);
    if (surface.flux === 1) return [outer];
    return [radius * Math.sqrt((1 - surface.flux) / (4 * outerU)), outer];
  }

  function drawSection(canvas, slice, settings) {
    const { context: ctx, width, height } = canvasFrame(canvas);
    const radialTicks = [-1, -0.5, 0, 0.5, 1].map(factor => factor * radius);
    const limit = 1.25 * radius;
    const layer = layers[slice.layer];
    if (slice.horizontal) {
      const { project } = drawAxes(ctx, width, height, [-limit, limit, -limit, limit], radialTicks, radialTicks, true);
      const bands = fluxSurfaces.map(surface => ({
        flux: surface.flux,
        curves: radiiAt(surface, slice.height).map(circle),
      }));
      drawBands(ctx, bands, project, layer, settings);
      if (!bands[0].curves.length) ctx.fillText("切面未穿过等离子体", ...project([0, 0]));
      return;
    }

    const zLimit = 1.16 * halfLength;
    const axialTicks = [-1, -0.5, 0, 0.5, 1].map(factor => factor * halfLength);
    const { project } = drawAxes(ctx, width, height, [-zLimit, zLimit, -limit, limit],
      axialTicks, radialTicks, false, ["Z", "X′"]);
    const projectLongitudinal = ([r, z]) => project([z, r]);
    drawBands(ctx, longitudinalBands, projectLongitudinal, layer, settings);
    if (!layer) {
      axialArrow(ctx, projectLongitudinal, 0.22 * radius, 0.14 * halfLength, -1, "#f7c784");
      axialArrow(ctx, projectLongitudinal, 0.87 * radius, 0.14 * halfLength, 1, "#7ef4e0");
    }
    drawMagneticPoints(ctx, projectLongitudinal, [data.axis, reflect(data.axis)], data.xPoints);
  }

  const orbitOptions = {
    widthExtent: 2.33 * halfLength,
    heightExtent: 2.4 * radius,
    sideways: true,
    embeddedOverlay: true,
    radiiAt,
    fluxAt: (r, z) => {
      const u = (r / radius) ** 2;
      const v = z / halfLength;
      return Math.max(0, Math.min(1, 1 - 4 * u * (1 - u - v ** 2)));
    },
  };
  const field = (1000 * data.axialFieldScaleT).toFixed(1);
  return {
    drawOrbit: (canvas, view, slice, settings, showCut, showAxis) =>
      drawAxisymmetricOrbit(canvas, data, view, slice, settings, showCut, showAxis ? [data.axis] : [], orbitOptions),
    drawSection,
    angle: 135,
    cutByDefault: true,
    heightLimit: halfLength,
    overlayLabel: "磁轴环",
    orbitLabel: "轴对称场反位形分离面三维视图",
    poloidalLabel: "纵剖面 Z–X′",
    horizontalLabel: "端视剖面 X–Y",
    boundaryLabel: "分离面",
    axisLabel: "O 点（磁轴环）",
    xPoints: true,
    poloidalNote: "FRC 平衡为轴对称。环向角改变三维剖切方位。几何图层用箭头标出中平面近轴和外侧相反的轴向磁场方向。",
    horizontalNote: "调节轴向位置 Z 可查看分离面内的端视截面。三维剖切保留 Z 小于切面高度的一侧。",
    fluxLabel: "归一化极向磁通",
    sourceLabel: "Solov’ev 解析平衡",
    scaleSourceLabel: "C-2W 模拟尺度",
    parameters: [
      ["分离面中平面半径 Rₛ", `${radius.toFixed(2)} m`, "C-2W 模拟尺度"],
      ["分离面轴向全长 Lₛ", `${(2 * halfLength).toFixed(2)} m`, "C-2W 模拟尺度"],
      ["伸长比 Lₛ/(2Rₛ)", (halfLength / radius).toFixed(2)],
      ["磁轴环半径 R", `${data.axis[0].toFixed(3)} m`],
      ["轴向磁场 Bz（几何轴 / 中平面边缘）", `−${field} / +${field} mT`],
      ["环向磁场 Bφ", "0 T"],
      ["环向等离子体电流 Iφ", `${(data.plasmaCurrentMA * 1e3).toFixed(0)} kA`],
      ["俘获极向磁通 |ΔΨ|", `${(1e3 * data.trappedPoloidalFluxWb).toFixed(1)} mWb`, "C-2W 模拟尺度"],
    ],
  };
}
