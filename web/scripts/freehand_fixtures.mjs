// Reference output of the real perfect-freehand for the Python port packages/draw/src/manypens/draw/freehand.py
// (tests/unit/test_freehand_port.py). Calls getStroke the way web/draw/board/shapes.ts does (case "freehand").
//
//   node web/scripts/freehand_fixtures.mjs > tests/unit/fixtures/freehand_strokes.json
import { getStroke } from "perfect-freehand";

// fixed randomness, so that the fixture stays reproducible
function mulberry32(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const r2 = (v) => Math.round(v * 100) / 100;

const OPTIONS = (strokeWidth) => ({ size: 4 + 2 * strokeWidth, thinning: 0.6, smoothing: 0.5, streamline: 0.5,
  simulatePressure: false });

// same as densify in shapes.ts; web/draw/freehand.test.ts checks that both are equal
function densify(pts) {
  if (pts.length < 2) return pts;
  const steps = [];
  let total = 1;
  for (let i = 1; i < pts.length; i++) {
    const dx = pts[i][0] - pts[i - 1][0], dy = pts[i][1] - pts[i - 1][1];
    const n = Math.min(64, Math.max(1, Math.ceil(Math.sqrt(dx * dx + dy * dy) / 4)));
    steps.push(n);
    total += n;
  }
  if (total > 20000) return pts;
  const out = [pts[0]];
  for (let i = 1; i < pts.length; i++) {
    const a = pts[i - 1], b = pts[i];
    const dx = b[0] - a[0], dy = b[1] - a[1];
    const n = steps[i - 1];
    for (let k = 1; k <= n; k++) {
      const t = k / n;
      out.push([a[0] + dx * t, a[1] + dy * t, a[2] + (b[2] - a[2]) * t]);
    }
  }
  return out;
}

// outline: getStroke itself (the port), d: the path that shapes.ts draws (with densify)
function browserStroke(pts, strokeWidth) {
  const full = pts.map(([px, py, p]) => [px, py, p ?? 0.5]);
  const outline = getStroke(full, OPTIONS(strokeWidth));
  const drawn = getStroke(densify(full), OPTIONS(strokeWidth));
  const d = drawn.map(([px, py], i) => `${i ? "L" : "M"}${px.toFixed(2)} ${py.toFixed(2)}`).join("") + "Z";
  return { outline, d };
}

function wobbly(seed, n, { pressure = true, step = 3, raw = false } = {}) {
  const rnd = mulberry32(seed);
  const pts = [];
  let x = 100 + rnd() * 50, y = 100 + rnd() * 50, a = rnd() * Math.PI * 2;
  for (let i = 0; i < n; i++) {
    a += (rnd() - 0.5) * 0.6;
    x += Math.cos(a) * step * (0.5 + rnd());
    y += Math.sin(a) * step * (0.5 + rnd());
    const px = raw ? x : r2(x), py = raw ? y : r2(y);
    pts.push(pressure ? [px, py, raw ? rnd() : r2(0.2 + rnd() * 0.8)] : [px, py]);
  }
  return pts;
}

const cases = [];
const add = (name, points, strokeWidth) => cases.push({ name, points, strokeWidth, ...browserStroke(points, strokeWidth) });

add("one-point", [[50, 60, 0.5]], 2);
add("one-point-no-pressure", [[50.25, 60.75]], 1);
add("one-point-sw4", [[-12.5, 33.125, 0.9]], 4);
add("two-points", [[10, 10, 0.5], [40, 25, 0.5]], 2);
add("two-points-no-pressure", [[10, 10], [12, 11]], 1);
add("two-points-same", [[10, 10, 0.5], [10, 10, 0.5]], 2);
add("three-points", [[0, 0, 0.3], [20, 5, 0.6], [40, 0, 0.9]], 2);
add("three-points-short", [[0, 0], [1, 1], [2, 0]], 4);
add("five-points", [[0, 0, 0.5], [10, 10, 0.5], [20, 0, 0.5], [30, 10, 0.5], [40, 0, 0.5]], 2);
add("five-points-varying", [[5, 5, 0.1], [15, 8, 0.4], [25, 12, 1], [35, 10, 0.7], [45, 4, 0.2]], 1);
add("long-200-sw1", wobbly(1, 200), 1);
add("long-200-sw2", wobbly(2, 200), 2);
add("long-200-sw4", wobbly(3, 200), 4);
add("long-200-no-pressure", wobbly(4, 200, { pressure: false }), 2);
add("long-200-raw-doubles", wobbly(5, 200, { raw: true }), 2);
add("long-200-dense", wobbly(6, 200, { step: 0.4 }), 2);
add("long-200-sparse", wobbly(7, 200, { step: 25 }), 4);
add("medium-40", wobbly(8, 40), 2);
add("mixed-pressure", wobbly(9, 30).map((p, i) => (i % 3 ? p : [p[0], p[1]])), 2);
add("sharp-corner-v", [[0, 0, 0.5], [10, 20, 0.5], [20, 40, 0.5], [30, 60, 0.5], [40, 40, 0.5], [50, 20, 0.5], [60, 0, 0.5]], 2);
add("sharp-corner-reverse", [[0, 0], [20, 0], [40, 0], [60, 0], [80, 0], [60, 0], [40, 0], [20, 0], [0, 0]], 2);
add("zigzag", Array.from({ length: 30 }, (_, i) => [i * 8, i % 2 ? 30 : 0, 0.5]), 1);
add("square-corners", [[0, 0], [50, 0], [100, 0], [100, 50], [100, 100], [50, 100], [0, 100], [0, 50], [0, 0]], 4);
add("closed-loop", Array.from({ length: 61 }, (_, i) => {
  const a = (i / 60) * Math.PI * 2;
  return [r2(200 + Math.cos(a) * 60), r2(150 + Math.sin(a) * 40), r2(0.5 + 0.3 * Math.sin(a * 3))];
}), 2);
add("duplicate-consecutive", [[0, 0, 0.5], [0, 0, 0.5], [10, 5, 0.5], [10, 5, 0.5], [10, 5, 0.6], [25, 15, 0.5], [25, 15, 0.5], [40, 10, 0.5]], 2);
add("all-duplicates", [[7, 7, 0.5], [7, 7, 0.5], [7, 7, 0.5], [7, 7, 0.5]], 2);
add("pressure-extremes", [[0, 0, 0], [10, 0, 1], [20, 0, 0], [30, 0, 1], [40, 0, 0], [50, 0, 1]], 2);
add("negative-coords", wobbly(10, 50).map(([x, y, p]) => [-x, -y, p]), 2);
add("large-coords", wobbly(11, 60).map(([x, y, p]) => [x * 37 + 12000, y * 41 - 8000, p]), 2);
add("straight-line-many", Array.from({ length: 100 }, (_, i) => [i * 2, i, 0.5]), 1);
add("closed-triangle-sparse", [[0, 80, 0.5], [40, 0, 0.5], [80, 80, 0.5], [0, 80, 0.5]], 2);
add("roof-sparse-two-values", [[0, 60], [50, 0], [100, 60]], 2);
// upper limits of densify: at most 64 per segment, at most 20,000 in total
add("huge-segments", [[0, 0, 0.5], [1000000, 0, 0.5], [1000000, 3000, 0.5]], 2);
add("over-point-budget", Array.from({ length: 400 }, (_, i) => [i * 300, (i % 2) * 300, 0.5]), 1);
add("tiny-moves", Array.from({ length: 50 }, (_, i) => [100 + i * 0.05, 100 + (i % 2) * 0.05, 0.5]), 2);

process.stdout.write(JSON.stringify(cases) + "\n");
