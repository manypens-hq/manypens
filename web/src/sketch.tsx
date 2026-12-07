// Emblem of a workspace: a small rectangle with hatching and the initial letter, drawn like a labeled element on
// the canvas (Rough.js, font Kalam, fill colors of the style panel). The ID of the workspace seeds stroke and
// color, so that the same workspace looks the same everywhere. Decoration only; the text next to it carries the
// name.
import { useMemo } from "react";
import rough from "roughjs";
import { nightColor, useDark } from "./theme";

const INK = "#1e1e1e";
// Hatching: in the light scheme the fill color of the style panel; on a dark card the strong stroke color of the
// same family, because the converted fill color would hardly be visible there
const FILLS: { light: string; dark: string }[] = [
  { light: "#a5d8ff", dark: "#1971c2" },
  { light: "#b2f2bb", dark: "#2f9e44" },
  { light: "#ffec99", dark: "#f08c00" },
  { light: "#ffc9c9", dark: "#e03131" },
];

/** FNV-1a over the characters of the ID: same ID, same number. */
function hash(text: string): number {
  let h = 2166136261;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

export function SketchTile(props: { id: string; name: string; size?: number }) {
  const size = props.size ?? 36;
  const night = useDark();
  const { paths, hatch } = useMemo(() => {
    const h = hash(props.id);
    const hatch = FILLS[h % FILLS.length];
    const g = rough.generator();
    const large = size >= 40;
    const inset = large ? 3 : 2.5;
    const edge = size - 2 * inset;
    const seed = (h % 2147483646) + 1;
    // Hatching a little smaller than the outline, so that its ends do not reach over the edge
    const fill = g.rectangle(inset + 1, inset + 1, edge - 2, edge - 2, {
      seed,
      roughness: 0.5,
      stroke: "none",
      fill: hatch.light,
      fillStyle: "hachure",
      hachureGap: large ? 5 : 4.25,
      fillWeight: large ? 1.5 : 1.3,
    });
    const outline = g.rectangle(inset, inset, edge, edge, { seed, roughness: 0.7, bowing: 0.8, stroke: INK, strokeWidth: large ? 1.5 : 1.2 });
    const paths = [...g.toPaths(fill), ...g.toPaths(outline)].filter((p) => p.stroke !== "none" || (p.fill && p.fill !== "none"));
    return { paths, hatch };
  }, [props.id, size]);
  const tone = (color: string) => (night ? nightColor(color === hatch.light ? hatch.dark : color) : color);
  const letter = Array.from(props.name.trim())[0]?.toUpperCase() ?? "";
  return (
    <span className="sketch-tile" aria-hidden="true" style={{ width: size, height: size, fontSize: Math.round(size * 0.5) }}>
      <svg viewBox={`0 0 ${size} ${size}`} width={size} height={size} focusable="false">
        {paths.map((p, i) => (
          <path
            key={i}
            d={p.d}
            stroke={tone(p.stroke)}
            strokeWidth={p.strokeWidth}
            strokeOpacity={night && p.stroke === hatch.light ? 0.55 : undefined}
            fill={tone(p.fill ?? "none")}
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        ))}
      </svg>
      <span className="sketch-letter">{letter}</span>
    </span>
  );
}

/** Empty list: an empty sheet with a first stroke, drawn as on the canvas, with the text of the list and, where
 * people can create something themselves, a sentence about that. Fixed seeds, so it always looks the same. */
export function EmptyState(props: { text: string; hint?: string }) {
  const night = useDark();
  const paths = useMemo(() => {
    const g = rough.generator();
    const sheet = g.rectangle(6, 8, 84, 60, { seed: 21, roughness: 0.9, bowing: 0.8, stroke: INK, strokeWidth: 1.4, strokeLineDash: [5, 5] });
    const note = g.rectangle(18, 20, 30, 22, { seed: 5, roughness: 0.6, stroke: "none", fill: FILLS[2].light, fillStyle: "hachure", hachureGap: 4.5, fillWeight: 1.3 });
    const noteEdge = g.rectangle(17, 19, 32, 24, { seed: 5, roughness: 0.7, stroke: INK, strokeWidth: 1.2 });
    const stroke = g.curve([[54, 52], [62, 40], [68, 50], [78, 34]], { seed: 9, roughness: 0.8, stroke: "#1971c2", strokeWidth: 1.8 });
    return [sheet, note, noteEdge, stroke].flatMap((shape) => g.toPaths(shape)).filter((p) => p.stroke !== "none" || (p.fill && p.fill !== "none"));
  }, []);
  const tone = (color: string) => (night ? nightColor(color === FILLS[2].light ? FILLS[2].dark : color) : color);
  return (
    <div className="empty-state">
      <svg viewBox="0 0 96 76" width="96" height="76" aria-hidden="true" focusable="false">
        {paths.map((p, i) => (
          <path key={i} d={p.d} stroke={tone(p.stroke)} strokeWidth={p.strokeWidth} fill={tone(p.fill ?? "none")} strokeLinecap="round" strokeLinejoin="round"
            strokeDasharray={i === 0 ? "5 5" : undefined} strokeOpacity={i === 0 ? 0.45 : undefined} />
        ))}
      </svg>
      <p>{props.text}</p>
      {props.hint && <p className="muted">{props.hint}</p>}
    </div>
  );
}
