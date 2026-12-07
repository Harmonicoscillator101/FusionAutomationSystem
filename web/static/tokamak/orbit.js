import { layers } from "./model.js";
import { canvasFrame, crossingRadii, drawBands, interiorFluxLevels, layerColor, path } from "./section.js";

const turn = 2 * Math.PI;

function revolve([r, z], angle) {
  return [r * Math.cos(angle), r * Math.sin(angle), z];
}

function clipAtHeight(points, height) {
  const clipped = [];
  points.forEach(([r, z], index) => {
    const [nextR, nextZ] = points[(index + 1) % points.length];
    if (z < height) clipped.push([r, z]);
    if ((z < height) !== (nextZ < height)) {
      clipped.push([r + (nextR - r) * (height - z) / (nextZ - z), height]);
    }
  });
  return clipped;
}

export function drawAxisymmetricOrbit(canvas, data, view, slice, settings, showCut, overlayRings, options = {}) {
  const { widthExtent = 4.15, heightExtent = 3.6, sideways = false, embeddedOverlay = false, fluxAt,
    radiiAt = (surface, height) => crossingRadii(surface.points, height) } = options;
  const { context: ctx, width, height } = canvasFrame(canvas);
  const poloidalCut = showCut && !slice.horizontal;
  const horizontalCut = showCut && slice.horizontal;
  const edge = horizontalCut
    ? clipAtHeight(data.boundary, slice.height)
    : data.boundary.filter((_, index) => index % 2 === 0);
  const segments = 72;
  const start = poloidalCut ? slice.angle * Math.PI / 180 : 0;
  const span = poloidalCut ? 0.75 * turn : turn;
  const end = start + span;
  const scale = Math.min(width / widthExtent, height / heightExtent) * view.zoom;
  const c = Math.cos(view.yaw);
  const s = Math.sin(view.yaw);
  const cp = Math.cos(view.pitch);
  const sp = Math.sin(view.pitch);
  const project = ([x, y, z]) => {
    const side = x * c - y * s;
    const front = x * s + y * c;
    const vertical = z * cp - front * sp;
    const [screenX, screenY] = sideways ? [vertical, -side] : [side, vertical];
    return [width / 2 + screenX * scale, height / 2 - screenY * scale, front * cp + z * sp];
  };
  const drawables = [];
  const add = (points, draw, offset = 0) => {
    drawables.push({ depth: points.reduce((sum, point) => sum + point[2], 0) / points.length + offset, draw });
  };
  const fillFace = (face, color) => {
    add(face, () => {
      path(ctx, face);
      ctx.fillStyle = color;
      ctx.strokeStyle = color;
      ctx.lineWidth = 0.65;
      ctx.fill();
      ctx.stroke();
    });
  };
  const strokeLine = (points, color, width, offset) => {
    add(points, () => {
      path(ctx, points, false);
      ctx.strokeStyle = color;
      ctx.lineWidth = width;
      ctx.stroke();
    }, offset);
  };
  const rings = Array.from({ length: segments + 1 }, (_, step) => {
    const angle = start + span * step / segments;
    return edge.map(point => project(revolve(point, angle)));
  });

  // Plane normal from the poloidal section, then rotate it around the symmetry axis.
  const orientation = Math.sign(edge.reduce((area, [r, z], index) => {
    const [nextR, nextZ] = edge[(index + 1) % edge.length];
    return area + r * nextZ - z * nextR;
  }, 0));
  const normals = edge.map(([r, z], j) => {
    const [nextR, nextZ] = edge[(j + 1) % edge.length];
    const dr = nextR - r;
    const dz = nextZ - z;
    const length = Math.hypot(dr, dz) || 1;
    return [orientation * dz / length, -orientation * dr / length];
  });

  for (let i = 0; i < segments; i++) {
    const angle = start + span * (i + 0.5) / segments + view.yaw;
    edge.forEach(([radius, z], j) => {
      const next = (j + 1) % edge.length;
      if (radius === 0 && edge[next][0] === 0) return;
      if (fluxAt && horizontalCut && z === slice.height && edge[next][1] === slice.height) return;
      const face = [rings[i][j], rings[i][next], rings[i + 1][next], rings[i + 1][j]];
      const [radial, vertical] = normals[j];
      const light = Math.max(0, radial * (-0.46 * Math.cos(angle) + 0.52 * Math.sin(angle)) + 0.71 * vertical);
      const color = `hsl(173 53% ${22 + 28 * light}%)`;
      fillFace(face, color);
    });
  }

  const layer = layers[slice.layer];
  const range = slice.colorDomain ?? layer?.domain(settings);
  const capColor = (r, z) => {
    if (!layer) return "#183a42";
    const [minimum, maximum] = range;
    const fraction = (layer.at(fluxAt(r, z), settings) - minimum) / (maximum - minimum);
    return `rgb(${layerColor(fraction).join(" ")})`;
  };
  const cutCurves = [{ flux: 1, points: data.boundary },
    ...data.surfaces.filter(surface => interiorFluxLevels.has(surface.flux))];

  if (poloidalCut && fluxAt) {
    // Local faces give the cut plane the same depth sorting as the curved surface.
    const radialSteps = 24;
    for (const angle of [start, end]) {
      const projectCut = point => project(revolve(point, angle));
      for (let i = 1; i < edge.length; i++) {
        const [[r0, z0], [r1, z1]] = [edge[i - 1], edge[i]];
        for (let j = 0; j < radialSteps; j++) {
          const u = j / radialSteps;
          const v = (j + 1) / radialSteps;
          const face = [[u * r0, z0], [v * r0, z0], [v * r1, z1], [u * r1, z1]].map(projectCut);
          fillFace(face, capColor((u + v) * (r0 + r1) / 4, (z0 + z1) / 2));
        }
      }
      for (const { flux, points } of cutCurves) {
        if (flux !== 1 && layer) continue;
        points.forEach((point, i) => {
          const next = points[(i + 1) % points.length];
          if (point[0] === 0 && next[0] === 0) return;
          strokeLine([projectCut(point), projectCut(next)], flux === 1 ? "#7ef4e0" : "#a9cad2",
            flux === 1 ? 1.4 : 0.8, 0.022);
        });
      }
    }
  } else if (poloidalCut) {
    const bands = [{ flux: 1, curves: [data.boundary] },
      ...data.surfaces.toReversed().map(({ flux, points }) => ({ flux, curves: [points] }))];
    for (const angle of [start, end]) {
      const makeSection = point => project(revolve(point, angle));
      const points = data.boundary.map(makeSection);
      add(points, () => drawBands(ctx, bands, makeSection, layer, settings, range));
    }
  }

  if (horizontalCut) {
    if (fluxAt) {
      const capRadius = Math.max(0, ...edge.filter(([, z]) => z === slice.height).map(([r]) => r));
      const radialSteps = 24;
      for (let j = 0; capRadius > 0 && j < radialSteps; j++) {
        const inner = capRadius * j / radialSteps;
        const outer = capRadius * (j + 1) / radialSteps;
        const color = capColor((inner + outer) / 2, slice.height);
        for (let i = 0; i < segments; i++) {
          const a = i * turn / segments;
          const b = (i + 1) * turn / segments;
          const face = [[inner, a], [outer, a], [outer, b], [inner, b]].map(([r, theta]) =>
            project(revolve([r, slice.height], theta))
          );
          fillFace(face, color);
        }
      }
    }
    for (const [index, curve] of cutCurves.entries()) {
      for (const radius of radiiAt(curve, slice.height)) {
        for (let i = 0; i < segments; i++) {
          const points = [i, i + 1].map(step =>
            project(revolve([radius, slice.height + 0.001], step * turn / segments))
          );
          strokeLine(points, index === 0 ? "#7ef4e0" : "#8cbac9", index === 0 ? 1.5 : 0.8, fluxAt ? 0.006 : 0);
        }
      }
    }
  }

  for (const ring of overlayRings) {
    if (embeddedOverlay) continue;
    for (let i = 0; i < segments; i++) {
      const points = [i, i + 1].map(step => project(revolve(ring, step * turn / segments)));
      strokeLine(points, "#e9a96c", 1.3);
    }
  }

  drawables.sort((a, b) => a.depth - b.depth);
  for (const { draw } of drawables) draw();

  if (embeddedOverlay) {
    ctx.save();
    ctx.strokeStyle = "#f7c784";
    ctx.lineWidth = 1.5;
    ctx.setLineDash([5, 3]);
    for (const ring of overlayRings) {
      if (horizontalCut && ring[1] > slice.height) continue;
      const points = Array.from({ length: segments + 1 }, (_, i) =>
        project(revolve(ring, start + span * i / segments))
      );
      path(ctx, points, false);
      ctx.stroke();
    }
    ctx.restore();
  }
}
