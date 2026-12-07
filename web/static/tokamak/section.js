import { layers } from "./model.js";

const palette = [
  [24, 27, 77], [73, 43, 132], [168, 63, 113], [232, 117, 75], [255, 227, 139],
];

export function layerColor(fraction) {
  const position = Math.max(0, Math.min(1, fraction)) * (palette.length - 1);
  const first = Math.min(palette.length - 2, Math.floor(position));
  return palette[first].map((value, channel) =>
    Math.round(value + (palette[first + 1][channel] - value) * (position - first))
  );
}

function layerFraction(value, minimum, maximum) {
  return maximum === minimum ? 0 : Math.max(0, Math.min(1, (value - minimum) / (maximum - minimum)));
}

export const interiorFluxLevels = new Set([0.2, 0.4, 0.6, 0.8, 0.95]);

export function drawBands(ctx, bands, project, layer, settings, domain = layer?.domain(settings)) {
  const [minimum, maximum] = domain ?? [0, 1];
  for (const [i, { flux, curves }] of bands.entries()) {
    const outline = i === 0 || interiorFluxLevels.has(flux);
    if (!curves.length || (!layer && !outline)) continue;
    ctx.beginPath();
    for (const curve of curves) {
      curve.forEach((point, j) => {
        const [x, y] = project(point);
        if (j === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.closePath();
    }
    if (layer || i === 0) {
      const fraction = layer ? layerFraction(layer.at(flux, settings), minimum, maximum) : 0;
      ctx.fillStyle = layer ? `rgb(${layerColor(fraction).join(" ")})` : "#183a42";
      ctx.fill("evenodd");
    }
    if (outline) {
      ctx.strokeStyle = i === 0 ? "#7ef4e0" : "#a9cad2";
      ctx.lineWidth = i === 0 ? 1.6 : 0.85;
      ctx.stroke();
    }
  }
}

export function path(context, points, closed = true) {
  context.beginPath();
  points.forEach(([x, y], index) => index ? context.lineTo(x, y) : context.moveTo(x, y));
  if (closed) context.closePath();
}

export function canvasFrame(canvas) {
  const { width, height } = canvas.getBoundingClientRect();
  const ratio = Math.min(window.devicePixelRatio || 1, 2);
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const context = canvas.getContext("2d");
  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  return { context, width, height };
}

function fluxAt(grid, r, z) {
  const nr = grid.values.length - 1;
  const nz = grid.values[0].length - 1;
  const x = (r - grid.rMin) / (grid.rMax - grid.rMin) * nr;
  const y = (z - grid.zMin) / (grid.zMax - grid.zMin) * nz;
  if (x < 0 || x > nr || y < 0 || y > nz) return 1;
  const i = Math.min(nr - 1, Math.floor(x));
  const j = Math.min(nz - 1, Math.floor(y));
  const upper = grid.values[i][j] * (i + 1 - x) + grid.values[i + 1][j] * (x - i);
  const lower = grid.values[i][j + 1] * (i + 1 - x) + grid.values[i + 1][j + 1] * (x - i);
  return Math.max(0, Math.min(1, upper * (j + 1 - y) + lower * (y - j)));
}

export function crossingRadii(points, z) {
  const radii = [];
  points.forEach(([r, h], index) => {
    const [nextR, nextH] = points[(index + 1) % points.length];
    if ((h > z) !== (nextH > z)) radii.push(r + (nextR - r) * (z - h) / (nextH - h));
  });
  return radii.sort((a, b) => a - b);
}

function drawHeatmap(ctx, grid, settings, slice, project, unproject, box, boundaries) {
  const layer = layers[slice.layer];
  const [minimum, maximum] = slice.colorDomain ?? layer.domain(settings);
  const colors = Array.from({ length: 256 }, (_, index) => layerColor(index / 255));
  const raster = document.createElement("canvas");
  raster.width = box.width;
  raster.height = box.height;
  const rasterContext = raster.getContext("2d");
  const image = rasterContext.createImageData(raster.width, raster.height);
  for (let y = 0; y < raster.height; y++) {
    for (let x = 0; x < raster.width; x++) {
      const [first, second] = unproject(box.left + x + 0.5, box.top + y + 0.5);
      const [r, z] = slice.horizontal
        ? [Math.hypot(first, second), slice.height] : [first, second];
      const flux = fluxAt(grid, r, z);
      const value = layer.at(flux, settings);
      const color = colors[Math.round(255 * layerFraction(value, minimum, maximum))];
      image.data.set(color, 4 * (y * raster.width + x));
      image.data[4 * (y * raster.width + x) + 3] = 255;
    }
  }
  rasterContext.putImageData(image, 0, 0);
  ctx.save();
  if (slice.horizontal) {
    ctx.beginPath();
    const center = project([0, 0]);
    for (const radius of boundaries) {
      const size = project([radius, 0])[0] - center[0];
      ctx.moveTo(center[0] + size, center[1]);
      ctx.arc(...center, size, 0, 2 * Math.PI);
    }
    ctx.clip("evenodd");
  } else {
    path(ctx, boundaries.map(project));
    ctx.clip();
  }
  ctx.drawImage(raster, box.left, box.top);
  ctx.restore();
}

export function drawAxes(ctx, width, height, bounds, xTicks, yTicks, horizontal, labels = horizontal ? ["X", "Y"] : ["R", "Z"]) {
  const [xMin, xMax, yMin, yMax] = bounds;
  const scale = Math.min((width - 75) / (xMax - xMin), (height - 71) / (yMax - yMin));
  const left = (width - (xMax - xMin) * scale) / 2 + 8;
  const top = (height - (yMax - yMin) * scale) / 2 - 5;
  const project = ([x, y]) => [left + (x - xMin) * scale, top + (yMax - y) * scale];
  const unproject = (x, y) => [(x - left) / scale + xMin, yMax - (y - top) / scale];
  const plotBox = {
    left: Math.floor(left),
    top: Math.floor(top),
    width: Math.ceil((xMax - xMin) * scale) + 1,
    height: Math.ceil((yMax - yMin) * scale) + 1,
  };
  const line = (points, color) => {
    path(ctx, points.map(project), false);
    ctx.strokeStyle = color;
    ctx.stroke();
  };
  ctx.lineWidth = 1;
  ctx.font = "12px system-ui";
  ctx.fillStyle = "#adbecc";
  ctx.textAlign = "center";
  for (const x of xTicks) {
    line([[x, yMin], [x, yMax]], x ? "#293a4b" : "#647c90");
    const [px, py] = project([x, yMin]);
    ctx.fillText(x.toFixed(1), px, py + 16);
  }
  ctx.textAlign = "right";
  for (const y of yTicks) {
    line([[xMin, y], [xMax, y]], y ? "#293a4b" : "#647c90");
    const [px, py] = project([xMin, y]);
    ctx.fillText(y.toFixed(1), px - 7, py + 4);
  }
  ctx.textAlign = "center";
  ctx.fillText(labels[0] + " (m)", width / 2, top + (yMax - yMin) * scale + 34);
  ctx.fillText(labels[1] + " (m)", left, top - 9);
  return { project, unproject, scale, plotBox };
}

export function drawSection(canvas, data, slice, settings) {
  const { context: ctx, width, height } = canvasFrame(canvas);
  const horizontal = slice.horizontal;
  const xyTicks = [-1.5, -1, -0.5, 0, 0.5, 1, 1.5];
  const { project, unproject, scale, plotBox } = horizontal
    ? drawAxes(ctx, width, height, [-1.65, 1.65, -1.65, 1.65], xyTicks, xyTicks, true)
    : drawAxes(ctx, width, height, [0, 1.8, -1.4, 1.4], [0, 0.5, 1, 1.5], [-1, -0.5, 0, 0.5, 1], false);
  const outline = horizontal ? crossingRadii(data.boundary, slice.height) : data.boundary;

  if (slice.layer !== "geometry") {
    drawHeatmap(ctx, data.fluxGrid, settings, slice, project, unproject, plotBox, outline);
  }

  function drawOutline(points, color, width) {
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    if (horizontal) {
      for (const radius of points) {
        ctx.beginPath();
        ctx.arc(...project([0, 0]), radius * scale, 0, 2 * Math.PI);
        ctx.stroke();
      }
    } else {
      path(ctx, points.map(project));
      if (slice.layer === "geometry" && points === outline) {
        ctx.fillStyle = "#183a42";
        ctx.fill();
      }
      ctx.stroke();
    }
  }
  drawOutline(outline, "#7ef4e0", 2);
  for (const surface of data.surfaces) {
    const points = horizontal ? crossingRadii(surface.points, slice.height) : surface.points;
    drawOutline(points, "#a9cad2", 0.85);
  }

  if (!horizontal) drawMagneticPoints(ctx, project, [data.axis], data.xPoints);
}

export function drawMagneticPoints(ctx, project, axes, xPoints) {
  ctx.fillStyle = "#fff";
  for (const point of axes) {
    ctx.beginPath();
    ctx.arc(...project(point), 3.2, 0, 2 * Math.PI);
    ctx.fill();
  }
  ctx.strokeStyle = "#f7c784";
  ctx.lineWidth = 2;
  for (const point of xPoints) {
    const [x, y] = project(point);
    path(ctx, [[x - 4, y - 4], [x + 4, y + 4]], false);
    ctx.moveTo(x + 4, y - 4);
    ctx.lineTo(x - 4, y + 4);
    ctx.stroke();
  }
}
