// Drawing next to sign-in and setup: a detail of a board, drawn with the same libraries as the canvas (Rough.js,
// perfect-freehand). Fixed seeds, so that it looks the same on every load. Decoration only.
// When the page opens it builds up once: the shapes appear one after another, the pointers glide into place
// (styles.css, scene-in and scene-glide); after that it stands still.
// In the dark scheme the same converted colors apply as on the canvas (theme.ts).
import { useMemo } from "react";
import rough from "roughjs";
import { getStroke } from "perfect-freehand";
import { t } from "./i18n";
import { nightColor, NIGHT_CANVAS, useDark } from "./theme";

/** Shape of the pointer: an arrowhead without a shaft. Drawn with round corners (stroke in the fill color) and a
 * halo in the color of the canvas, so that it stands out from elements below it. The tip is at (3, 2.6). */
export const POINTER_PATH = "M3 2.6v14.4l4.4-4 6.4-.5z";

const INK = "#1b1a18";
const CORAL = "#ec5d4b";
const BLUE = "#3186e9";
const STICKY = "#ffe8a3";
const SKY = "#cfe3fb";

type P = { d: string; stroke: string; strokeWidth: number; fill?: string };

function outline(points: number[][], size: number): string {
  const pts = getStroke(points, { size, thinning: 0.6, smoothing: 0.6, streamline: 0.5, simulatePressure: true });
  if (!pts.length) return "";
  return pts.reduce((acc, [x, y], i, arr) => {
    const [nx, ny] = arr[(i + 1) % arr.length];
    return acc + `${x.toFixed(1)},${y.toFixed(1)} ${((x + nx) / 2).toFixed(1)},${((y + ny) / 2).toFixed(1)} `;
  }, `M${pts[0][0].toFixed(1)},${pts[0][1].toFixed(1)} Q`) + "Z";
}

function build() {
  const g = rough.generator();
  const base = { roughness: 1.1, bowing: 1.2, strokeWidth: 2, stroke: INK };
  const shapes = [
    g.rectangle(64, 92, 196, 116, { ...base, seed: 11, fill: SKY, fillStyle: "hachure", hachureGap: 7, fillWeight: 1.2 }),
    g.rectangle(332, 60, 168, 132, { ...base, seed: 4, fill: STICKY, fillStyle: "solid", stroke: "#b8892a", strokeWidth: 1.5 }),
    g.ellipse(424, 330, 196, 120, { ...base, seed: 7, stroke: BLUE, strokeWidth: 2.2 }),
    g.polygon([[160, 284], [244, 348], [160, 412], [76, 348]], { ...base, seed: 9, fill: "#fbd5cf", fillStyle: "cross-hatch", hachureGap: 9, fillWeight: 1 }),
    g.line(268, 150, 322, 128, { ...base, seed: 2 }),
    g.line(312, 120, 323, 128, { ...base, seed: 3 }),
    g.line(312, 140, 323, 128, { ...base, seed: 5 }),
    g.curve([[248, 350], [300, 380], [324, 340]], { ...base, seed: 6, strokeLineDash: [8, 8] }),
    g.line(160, 214, 160, 272, { ...base, seed: 8 }),
    g.line(150, 260, 160, 274, { ...base, seed: 12 }),
    g.line(170, 260, 160, 274, { ...base, seed: 13 }),
  ];
  // per shape its paths and the moment at which it appears when the page opens (ms): first the rectangle, then
  // the arrow and the note, the arrow pointing down, the diamond, the dashed line, last the ellipse
  const delays = [0, 200, 620, 420, 120, 120, 120, 520, 320, 320, 320];
  const paths: (P & { delay: number })[] = shapes.flatMap((s, i) =>
    g.toPaths(s).map((p) => ({ d: p.d, stroke: p.stroke, strokeWidth: p.strokeWidth, fill: p.fill, delay: delays[i] ?? 0 })));
  // Handwriting strokes: lines on the note, a squiggle around the ellipse
  const lines = [
    [[354, 96], [380, 93], [420, 95], [470, 92]],
    [[354, 124], [392, 122], [446, 125]],
    [[354, 152], [376, 150], [410, 153], [430, 150]],
  ].map((pts) => outline(pts, 4));
  const loop: number[][] = [];
  for (let i = 0; i <= 44; i++) {
    const a = (i / 40) * Math.PI * 2 - 0.6;
    const r = 1 + 0.06 * Math.sin(i * 0.9);
    loop.push([424 + Math.cos(a) * 124 * r, 330 + Math.sin(a) * 82 * r]);
  }
  const scribble = outline(loop, 5);
  return { paths, lines, scribble };
}

/** Name tag: rectangle with round corners, the corner at the pointer tighter (like .pointer-name on the canvas). */
function tag(x: number, y: number, w: number, h: number): string {
  const [r, tight] = [h / 2, 3];
  return `M${x + tight} ${y}h${w - tight - r}a${r} ${r} 0 0 1 ${r} ${r}a${r} ${r} 0 0 1-${r} ${r}h-${w - 2 * r}a${r} ${r} 0 0 1-${r}-${r}v-${h - r - tight}a${tight} ${tight} 0 0 1 ${tight}-${tight}Z`;
}

/** Pointer of a participant as on the canvas (Presence.tsx), drawn a little larger here. */
function Cursor(props: { x: number; y: number; color: string; name: string; delay: number }) {
  return (
    <g transform={`translate(${props.x} ${props.y})`}>
      {/* the pointer glides into its place once when the page opens */}
      <g className="scene-cursor" style={{ animationDelay: `${props.delay}ms` }}>
      <g transform="scale(1.35) translate(-3 -2.6)">
        <path className="pointer-halo" d={POINTER_PATH} />
        <path d={POINTER_PATH} fill={props.color} stroke={props.color} strokeWidth="2" strokeLinejoin="round" />
      </g>
      <path d={tag(16, 19, props.name.length * 7.4 + 20, 22)} fill={props.color} />
      <text x="26" y="34.5" fill="#fff" fontSize="12.5" fontWeight="500" fontFamily="'Schibsted Grotesk', system-ui, sans-serif">
        {props.name}
      </text>
      </g>
    </g>
  );
}

export function AuthScene() {
  const art = useMemo(build, []);
  const night = useDark();
  const tone = (color: string) => (night ? nightColor(color) : color);
  return (
    <div className="auth-scene" aria-hidden="true">
      <svg viewBox="0 0 560 480" className="auth-scene-art" preserveAspectRatio="xMidYMid meet">
        {art.paths.map((p, i) => (
          <path key={i} className="scene-part" style={{ animationDelay: `${p.delay}ms` }} d={p.d} stroke={tone(p.stroke)} strokeWidth={p.strokeWidth} fill={tone(p.fill ?? "none")} strokeLinecap="round" strokeLinejoin="round" />
        ))}
        {art.lines.map((d, i) => (
          <path key={`l${i}`} className="scene-part" style={{ animationDelay: `${280 + i * 60}ms` }} d={d} fill={tone("#8a6a1f")} opacity="0.7" />
        ))}
        <path className="scene-part" style={{ animationDelay: "780ms" }} d={art.scribble} fill={CORAL} opacity="0.9" />
        <Cursor x={250} y={196} color={BLUE} name={t("scene.person")} delay={360} />
        <Cursor x={470} y={402} color={CORAL} name={t("scene.agent")} delay={940} />
        {/* Selection frame around the note, as in the editor */}
        <g className="scene-part" style={{ animationDelay: "480ms" }}>
          <rect x="324" y="52" width="184" height="148" rx="2" fill="none" stroke={BLUE} strokeWidth="1.25" strokeDasharray="5 4" />
          {[[324, 52], [508, 52], [324, 200], [508, 200]].map(([x, y]) => (
            <rect key={`${x}-${y}`} x={x - 4} y={y - 4} width="8" height="8" rx="2" fill={night ? NIGHT_CANVAS : "#fff"} stroke={BLUE} strokeWidth="1.25" />
          ))}
        </g>
      </svg>
    </div>
  );
}
