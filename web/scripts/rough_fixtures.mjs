// Reference output of the real rough.js for the Python port packages/draw/src/manypens/draw/rough.py
// (tests/unit/test_rough_port.py). Calls rough the way web/draw/board/shapes.ts does: roughOptions, seeded, toPaths.
//
//   node web/scripts/rough_fixtures.mjs > tests/unit/fixtures/rough_paths.json
//
// The fixture is the output of Node on arm64 (Node 22 and 24 give the same), where it comes out byte for byte. V8
// computes Math.sin and Math.cos with its own code, which the C++ compiler builds with FMA instructions (a*b+c in one
// step) on arm64 and without them on x86-64. On x86-64 a few numbers therefore differ in their last digits (16
// numbers in 5 of the cases, by at most 4 units in the last place); the port follows arm64 (_FMA in rough.py). The
// script refuses another architecture, so that the fixture does not change by accident; --any-arch writes the output
// all the same (the test compares the port without FMA with it).
import rough from "roughjs";

if (process.arch !== "arm64" && !process.argv.includes("--any-arch")) {
  process.stderr.write(
    `rough_fixtures.mjs: the fixture is the output of Node on arm64; on ${process.arch} V8 computes Math.sin and ` +
      "Math.cos without FMA, and a few numbers differ in their last digits. Run it on arm64, or pass --any-arch " +
      "to write the output of this architecture.\n",
  );
  process.exit(1);
}

const gen = rough.generator();

// same as roughOptions in shapes.ts, from a style instead of an element
function roughOptions(seed, s, fill = true) {
  const o = {
    seed,
    roughness: 1,
    bowing: 1,
    stroke: s.strokeColor,
    strokeWidth: s.strokeWidth,
    disableMultiStroke: s.strokeStyle !== "solid",
    preserveVertices: true,
  };
  if (fill && s.fill && s.fill.color) {
    o.fill = s.fill.color;
    o.fillStyle = s.fill.pattern;
    o.fillWeight = s.strokeWidth / 2;
    o.hachureGap = 4 + s.strokeWidth * 2;
  }
  return o;
}

// copy of seeded() from shapes.ts
function seeded(seed, fn) {
  let a = seed >>> 0;
  const original = Math.random;
  Math.random = () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
  try {
    return fn();
  } finally {
    Math.random = original;
  }
}

// points of the head as in arrowhead() in shapes.ts
function headPoints(tip, from, strokeWidth) {
  const ang = Math.atan2(tip[1] - from[1], tip[0] - from[0]);
  const len = 14 + 3 * strokeWidth;
  const a1 = ang + Math.PI - Math.PI / 7;
  const a2 = ang + Math.PI + Math.PI / 7;
  return [
    [tip[0] + len * Math.cos(a1), tip[1] + len * Math.sin(a1)],
    [tip[0], tip[1]],
    [tip[0] + len * Math.cos(a2), tip[1] + len * Math.sin(a2)],
  ];
}

const style = (strokeWidth, strokeStyle = "solid", color = null, pattern = "hachure") => ({
  strokeColor: "#1e1e1e",
  strokeWidth,
  strokeStyle,
  fill: { color, pattern },
});

const cases = [];
function add(name, kind, args, seed, options) {
  cases.push({ name, kind, args, seed, options });
}
const shape = (kind, w, h) => {
  if (kind === "rectangle") return ["rectangle", [0, 0, w, h]];
  if (kind === "ellipse") return ["ellipse", [w / 2, h / 2, w, h]];
  return ["polygon", [[[w / 2, 0], [w, h / 2], [w / 2, h], [0, h / 2]]]];
};

// closed shapes: every kind, every fill, solid and dashed, several seeds and sizes
const seeds = [1, 42, 123456, 987654321, 2147483646];
let si = 0;
for (const kind of ["rectangle", "ellipse", "diamond"]) {
  for (const pattern of [null, "solid", "hachure", "cross-hatch", "dots"]) {
    for (const strokeStyle of ["solid", "dashed"]) {
      const seed = seeds[si++ % seeds.length];
      const sw = [1, 2, 4][si % 3];
      // keep the dots fill small, otherwise the reference file gets very large
      const [w, h] = pattern === "dots" ? [[48, 30], [21.5, 37]][si % 2] : [[200, 120], [80, 60], [333.5, 47.25]][si % 3];
      const [k, args] = shape(kind, w, h);
      const color = pattern ? "#a5d8ff" : null;
      add(`${kind}-${pattern ?? "nofill"}-${strokeStyle}`, k, args, seed,
        roughOptions(seed, style(sw, strokeStyle, color, pattern ?? "hachure")));
    }
  }
}
// special cases
add("rectangle-small", "rectangle", [0, 0, 7, 5], 77, roughOptions(77, style(1, "solid", "#ffc9c9", "hachure")));
add("rectangle-seed0", "rectangle", [0, 0, 150, 90], 0, roughOptions(0, style(2, "solid", "#ffc9c9", "cross-hatch")));
add("rectangle-dots-wide", "rectangle", [0, 0, 180, 24], 31337, roughOptions(31337, style(4, "solid", "#b2f2bb", "dots")));
add("ellipse-wide", "ellipse", [400, 15, 800, 30], 555, roughOptions(555, style(2, "solid", "#ffec99", "hachure")));
add("ellipse-tall", "ellipse", [6, 250, 12, 500], 556, roughOptions(556, style(1, "dashed", "#ffec99", "hachure")));
add("ellipse-dots", "ellipse", [20, 15, 40, 30], 557, roughOptions(557, style(2, "dashed", "#ffec99", "dots")));
add("ellipse-small", "ellipse", [3, 2, 6, 4], 9, roughOptions(9, style(1)));
add("polygon-diamond-big", "polygon", [[[300, 0], [600, 200], [300, 400], [0, 200]]], 2024,
  roughOptions(2024, style(2, "solid", "#d0bfff", "cross-hatch")));
add("line-2pt-short", "linearPath", [[[0, 0], [6, 3]]], 11, roughOptions(11, style(1), false));
add("line-2pt-mid", "linearPath", [[[0, 0], [300, 120]]], 12, roughOptions(12, style(2), false));
add("line-2pt-long", "linearPath", [[[0, 0], [720, -260]]], 13, roughOptions(13, style(4, "dashed"), false));
add("line-3pt", "linearPath", [[[0, 0], [120, 80], [260, -40]]], 14, roughOptions(14, style(1), false));
add("line-3pt-dotted", "linearPath", [[[10, 10], [550, 30], [560, 600]]], 15, roughOptions(15, style(2, "dotted"), false));
{
  const pts = [[0, 0], [180, 90]];
  const p = headPoints(pts[1], pts[0], 2);
  add("arrowhead-arrow", "linearPath", [p], 16, { ...roughOptions(16, style(2), false), disableMultiStroke: false });
  add("arrowhead-triangle", "polygon", [p], 16, {
    ...roughOptions(16, style(2), false), fill: "#1e1e1e", fillStyle: "solid", disableMultiStroke: false,
  });
  const q = headPoints([-40, 300], [0, 0], 1);
  add("arrowhead-triangle-2", "polygon", [q], 17, {
    ...roughOptions(17, style(1, "dashed"), false), fill: "#1e1e1e", fillStyle: "solid", disableMultiStroke: false,
  });
}

for (const c of cases) {
  // copy the arguments: rough (hachure-fill) changes the points of the polygons while filling
  const args = JSON.parse(JSON.stringify(c.args));
  c.paths = seeded(c.seed, () => gen.toPaths(gen[c.kind](...args, c.options)));
}
process.stdout.write(JSON.stringify(cases) + "\n");
