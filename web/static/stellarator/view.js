import { layers } from "../tokamak/model.js";
import { canvasFrame, drawAxes, drawBands, interiorFluxLevels, path } from "../tokamak/section.js";

const radians = Math.PI / 180;
const meshStep = 3;

function toWorld([radius, z], angle) {
  return [radius * Math.cos(angle * radians), radius * Math.sin(angle * radians), z];
}

function atHeight(a, b, height) {
  const t = (height - a[2]) / (b[2] - a[2]);
  return [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]), height];
}

function clipFace(points, height) {
  const clipped = [];
  points.forEach((point, i) => {
    const next = points[(i + 1) % points.length];
    if (point[2] <= height) clipped.push(point);
    if ((point[2] > height) !== (next[2] > height)) clipped.push(atHeight(point, next, height));
  });
  return clipped;
}

function horizontalContours(mesh, cells, height) {
  const above = mesh.map(point => point[2] > height);
  const intersections = new Map();

  function connectTriangle(a, b, c) {
    const hits = [];
    for (const [i, j] of [[a, b], [b, c], [c, a]]) {
      if (above[i] === above[j]) continue;
      // Adjacent triangles share the intersection on their common edge, including at the seam.
      const key = Math.min(i, j) * mesh.length + Math.max(i, j);
      if (!intersections.has(key)) intersections.set(key, { point: atHeight(mesh[i], mesh[j], height), neighbors: [] });
      hits.push(intersections.get(key));
    }
    if (hits.length === 2) {
      hits[0].neighbors.push(hits[1]);
      hits[1].neighbors.push(hits[0]);
    }
  }

  for (const [a, b, c, d] of cells) {
    if (above[a] === above[b] && above[a] === above[c] && above[a] === above[d]) continue;
    connectTriangle(a, b, c);
    connectTriangle(a, c, d);
  }

  const loops = [];
  const visited = new Set();
  for (const start of intersections.values()) {
    if (visited.has(start)) continue;
    const loop = [];
    let node = start;
    let previous;
    while (node && !visited.has(node)) {
      visited.add(node);
      loop.push(node.point);
      const next = node.neighbors.find(candidate => candidate !== previous);
      previous = node;
      node = next;
    }
    if (node === start && loop.length >= 3) loops.push(loop);
  }
  return loops;
}

export function createStellaratorView(data) {
  const surfaces = data.surfaces.toReversed();
  const period = 360 / data.fieldPeriods;
  const poloidalCount = surfaces[0].sections[0].length;
  const ringCount = 360 / meshStep;
  const cells = Array.from({ length: ringCount * poloidalCount }, (_, i) => {
    const ring = Math.floor(i / poloidalCount);
    const nextRing = (ring + 1) % ringCount * poloidalCount;
    const j = i % poloidalCount;
    const next = (j + 1) % poloidalCount;
    return [i, ring * poloidalCount + next, nextRing + next, nextRing + j];
  });

  const boundary = surfaces[0].sections.flat();
  const maxRadius = Math.max(...boundary.map(([r]) => r));
  const maxHeight = Math.max(...boundary.map(([, z]) => Math.abs(z)));
  const axisRadii = data.axis.map(([r]) => r);
  const axisRange = `${Math.min(...axisRadii).toFixed(3)}–${Math.max(...axisRadii).toFixed(3)} m`;
  const fieldRange = data.axisToroidalFieldRangeT.map(value => value.toFixed(2)).join("–");
  const sample = (sections, angle) => sections[angle % period];
  const polarBands = angle => surfaces.map(({ flux, sections }) => ({ flux, curves: [sample(sections, angle)] }));
  const worldRing = (sections, angle) => sample(sections, angle).map(point => toWorld(point, angle));

  let lastHeight;
  let lastHorizontalBands;
  let meshes;
  function horizontalBands(height) {
    if (lastHeight === height) return lastHorizontalBands;
    meshes ??= surfaces.map(({ sections }) =>
      Array.from({ length: ringCount }, (_, i) => worldRing(sections, i * meshStep)).flat()
    );
    lastHorizontalBands = surfaces.map(({ flux }, i) => ({ flux, curves: horizontalContours(meshes[i], cells, height) }));
    lastHeight = height;
    return lastHorizontalBands;
  }

  function drawSection(canvas, slice, settings) {
    const { context: ctx, width, height } = canvasFrame(canvas);
    const xyTicks = [-6, -4, -2, 0, 2, 4, 6];
    const { project } = slice.horizontal
      ? drawAxes(ctx, width, height, [-6.6, 6.6, -6.6, 6.6], xyTicks, xyTicks, true)
      : drawAxes(ctx, width, height, [4.4, 6.45, -1.12, 1.12], [4.5, 5, 5.5, 6], [-1, -0.5, 0, 0.5, 1], false);
    const bands = slice.horizontal ? horizontalBands(slice.height) : polarBands(slice.angle);
    drawBands(ctx, bands, project, layers[slice.layer], settings);
    if (!slice.horizontal) {
      ctx.beginPath();
      ctx.arc(...project(sample(data.axis, slice.angle)), 3.2, 0, 2 * Math.PI);
      ctx.fillStyle = "#fff";
      ctx.fill();
    } else if (!bands[0].curves.length) {
      ctx.fillText("切面未与等离子体相交", ...project([0, 0]));
    }
  }

  function drawOrbit(canvas, view, slice, settings, showCut, showAxis) {
    const { context: ctx, width, height } = canvasFrame(canvas);
    const poloidalCut = showCut && !slice.horizontal;
    const horizontalCut = showCut && slice.horizontal;
    const start = poloidalCut ? slice.angle : 0;
    const span = poloidalCut ? 270 : 360;
    const end = start + span;
    const c = Math.cos(view.yaw);
    const s = Math.sin(view.yaw);
    const cp = Math.cos(view.pitch);
    const sp = Math.sin(view.pitch);
    const scale = Math.min(width / (2.17 * maxRadius), height / (1.7 * maxRadius + 2 * maxHeight)) * view.zoom;
    const project = ([x, y, z]) => {
      const side = x * c - y * s;
      const front = x * s + y * c;
      return [width / 2 + side * scale, height / 2 - (z * cp - front * sp) * scale, front * cp + z * sp];
    };
    const drawables = [];
    const add = (points, draw) => {
      const depth = points.reduce((sum, point) => sum + point[2], 0) / points.length;
      drawables.push({ depth, draw });
    };
    const rings = Array.from({ length: span / meshStep + 1 }, (_, i) =>
      worldRing(surfaces[0].sections, start + i * meshStep)
    );

    function addFace(face, light) {
      const points = face.map(project);
      const color = `hsl(173 53% ${22 + 28 * light}%)`;
      add(points, () => {
        path(ctx, points);
        ctx.fillStyle = color;
        ctx.strokeStyle = color;
        ctx.lineWidth = 0.65;
        ctx.fill();
        ctx.stroke();
      });
    }

    function addLine(segment, color, width) {
      const points = segment.map(project);
      add(points, () => {
        path(ctx, points, false);
        ctx.strokeStyle = color;
        ctx.lineWidth = width;
        ctx.stroke();
      });
    }

    for (let i = 0; i < rings.length - 1; i++) {
      for (let j = 0; j < poloidalCount; j++) {
        const next = (j + 1) % poloidalCount;
        const face = [rings[i][j], rings[i][next], rings[i + 1][next], rings[i + 1][j]];
        const [a, b, , d] = face;
        const tangent = b.map((value, k) => value - a[k]);
        const toroidal = d.map((value, k) => value - a[k]);
        const [x, y, z] = tangent.map((_, k) =>
          tangent[(k + 1) % 3] * toroidal[(k + 2) % 3] - tangent[(k + 2) % 3] * toroidal[(k + 1) % 3]
        );
        const light = Math.max(0, (-0.46 * (x * c - y * s) + 0.52 * (x * s + y * c) + 0.71 * z) / (Math.hypot(x, y, z) || 1));
        if (!horizontalCut) {
          addFace(face, light);
        } else {
          // Match the triangle mesh used by the X–Y contour calculation at the exposed edge.
          for (const triangle of [[a, b, face[2]], [a, face[2], d]]) {
            const clipped = clipFace(triangle, slice.height);
            if (clipped.length >= 3) addFace(clipped, light);
          }
        }
      }
    }

    if (poloidalCut) {
      for (const angle of [start, end]) {
        const bands = polarBands(angle);
        const projectCut = point => project(toWorld(point, angle));
        add(bands[0].curves[0].map(projectCut), () => drawBands(ctx, bands, projectCut, layers[slice.layer], settings));
      }
    }
    if (horizontalCut) {
      for (const { flux, curves } of horizontalBands(slice.height)) {
        if (flux !== 1 && !interiorFluxLevels.has(flux)) continue;
        for (const curve of curves) curve.forEach((point, i) =>
          addLine([point, curve[(i + 1) % curve.length]], flux === 1 ? "#7ef4e0" : "#a9cad2", flux === 1 ? 1.5 : 0.8)
        );
      }
    }
    if (showAxis) {
      for (let angle = start; angle < end; angle += meshStep) {
        const next = angle + meshStep;
        const points = [toWorld(sample(data.axis, angle), angle), toWorld(sample(data.axis, next), next)];
        if (horizontalCut) {
          const [a, b] = points;
          if (a[2] > slice.height && b[2] > slice.height) continue;
          if ((a[2] > slice.height) !== (b[2] > slice.height)) {
            points[a[2] > slice.height ? 0 : 1] = atHeight(a, b, slice.height);
          }
        }
        addLine(points, "#f7c784", 1.4);
      }
    }
    drawables.sort((a, b) => a.depth - b.depth);
    for (const { draw } of drawables) draw();
  }

  return {
    drawOrbit,
    drawSection,
    angle: 0,
    cutByDefault: false,
    heightLimit: Math.ceil(maxHeight * 100) / 100,
    overlayLabel: "磁轴",
    orbitLabel: "W7-X 五场周期磁面三维视图",
    xPoints: false,
    poloidalNote: "同一场周期内的 R–Z 截面随环向角 φ 变化，每 72° 重复。",
    horizontalNote: "X–Y 截面由三维磁面与所选高度相交得到。三维剖切保留切面以下的部分。",
    fluxLabel: "归一化环向磁通 s = ρ²",
    sourceLabel: "DESC W7-X 平衡样例",
    parameters: [
      ["场周期数 NFP", String(data.fieldPeriods)],
      ["磁轴环向磁场 |Bφ|", `${fieldRange} T`],
      ["磁轴半径 R 范围", axisRange],
      ["最后闭合磁面高度", `${(2 * maxHeight).toFixed(2)} m`],
      ["旋转变换 ι（磁轴 / 边缘）", `${data.rotationalTransform.axis.toFixed(3)} / ${data.rotationalTransform.edge.toFixed(3)}`],
      ["环向磁通 |Ψₜ|", `${Math.abs(data.toroidalFluxWb).toFixed(3)} Wb`],
    ],
  };
}
