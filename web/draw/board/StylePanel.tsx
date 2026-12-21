// Style panel: stroke color, fill with pattern, stroke width, stroke style, opacity per element, and the text color of
// labels. Which property applies depends on the type; the whole style is stored nevertheless.
import { t, type TextKey } from "../i18n";
import { SHAPES, type BoardElement, type ElementType, type FillPattern, type Style, type StrokeStyle } from "./model";
import { nightColor, useDark } from "@manypens/shell";

const STROKES: { color: string; key: TextKey }[] = [
  { color: "#1e1e1e", key: "color.black" },
  { color: "#e03131", key: "color.red" },
  { color: "#2f9e44", key: "color.green" },
  { color: "#1971c2", key: "color.blue" },
  { color: "#f08c00", key: "color.orange" },
];
const FILLS: { color: string | null; key: TextKey }[] = [
  { color: null, key: "color.none" },
  { color: "#ffc9c9", key: "color.lightRed" },
  { color: "#b2f2bb", key: "color.lightGreen" },
  { color: "#a5d8ff", key: "color.lightBlue" },
  { color: "#ffec99", key: "color.lightYellow" },
];
const PATTERNS: { value: FillPattern; key: TextKey }[] = [
  { value: "solid", key: "style.pattern.solid" },
  { value: "hachure", key: "style.pattern.hachure" },
  { value: "cross-hatch", key: "style.pattern.crossHatch" },
  { value: "dots", key: "style.pattern.dots" },
];
const WIDTHS: { value: 1 | 2 | 4; key: TextKey }[] = [
  { value: 1, key: "style.width.thin" },
  { value: 2, key: "style.width.medium" },
  { value: 4, key: "style.width.bold" },
];
const DASHES: { value: StrokeStyle; key: TextKey }[] = [
  { value: "solid", key: "style.dash.solid" },
  { value: "dashed", key: "style.dash.dashed" },
  { value: "dotted", key: "style.dash.dotted" },
];

const HAS_WIDTH: ElementType[] = [...SHAPES, "line", "arrow", "freehand"];
const HAS_DASH: ElementType[] = [...SHAPES, "line", "arrow"];

/** Picture of a choice instead of a word: fill pattern as a small square, stroke width and stroke style as a line.
 * Drawn in the text color; the button carries the label (aria-label). */
function Picture(props: { kind: FillPattern | "width" | "dash"; width?: number; dash?: StrokeStyle }) {
  const frame = <rect x="3.5" y="3.5" width="13" height="13" rx="2.5" fill="none" stroke="currentColor" strokeWidth="1.25" />;
  const line = (d: string) => <path d={d} stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" />;
  let body;
  switch (props.kind) {
    case "solid":
      body = <rect x="3.5" y="3.5" width="13" height="13" rx="2.5" fill="currentColor" stroke="currentColor" strokeWidth="1.25" />;
      break;
    case "hachure":
      body = <>{frame}{line("M5.5 11 11 5.5")}{line("M5.5 15 15 5.5")}{line("M9.5 15 15 9.5")}</>;
      break;
    case "cross-hatch":
      body = <>{frame}{line("M5.5 11 11 5.5")}{line("M5.5 15 15 5.5")}{line("M9.5 15 15 9.5")}{line("M9 5.5 14.5 11")}{line("M5.5 5.5 14.5 14.5")}{line("M5.5 9.5 11 15")}</>;
      break;
    case "dots":
      body = <>{frame}{[[7, 7], [13, 7], [10, 10], [7, 13], [13, 13]].map(([x, y]) => <circle key={`${x}-${y}`} cx={x} cy={y} r="1.1" fill="currentColor" />)}</>;
      break;
    case "width":
      body = <path d="M3.5 10h13" stroke="currentColor" strokeWidth={props.width} strokeLinecap="round" />;
      break;
    default:
      body = (
        <path d="M3 10h14" stroke="currentColor" strokeWidth="2" strokeLinecap="round"
          strokeDasharray={props.dash === "dashed" ? "3.5 3.5" : props.dash === "dotted" ? "0.1 3.4" : undefined} />
      );
  }
  return (
    <svg className="style-picture" width="20" height="20" viewBox="0 0 20 20" fill="none" aria-hidden="true" focusable="false">
      {body}
    </svg>
  );
}

/** Change of the style; for the fill only the clicked property (color or pattern), the other one every element
 * keeps for itself. */
export type StylePatch = Partial<Omit<Style, "fill">> & { fill?: Partial<Style["fill"]> };

export function mergeStyle(style: Style, patch: StylePatch): Style {
  return { ...style, ...patch, fill: { ...style.fill, ...(patch.fill ?? {}) } };
}

/** Common value of all styles, or undefined if they differ. */
function common<T>(styles: Style[], get: (s: Style) => T): T | undefined {
  const first = JSON.stringify(get(styles[0]));
  return styles.every((s) => JSON.stringify(get(s)) === first) ? get(styles[0]) : undefined;
}

export function StylePanel(props: {
  elements: BoardElement[];
  types: ElementType[];
  current: Style;
  onChange: (patch: StylePatch) => void;
  /** Text color of the labels of the selected elements (shown when one of them has a label). */
  onTextColor?: (color: string) => void;
  /** Distance from the left edge when a bar stands there; otherwise the usual place from the stylesheet. */
  left?: number;
  /** On a small screen the panel would cover much of the canvas: it folds up into one button that opens it.
   * `open` says whether it is unfolded, `onToggle` switches; without `onToggle` the panel is always open. */
  open?: boolean;
  onToggle?: () => void;
}) {
  const { elements, types, current, onChange } = props;
  // Swatches show the color the way the canvas draws it (converted in the dark scheme)
  const night = useDark();
  const styles = elements.length ? elements.map((e) => e.style) : [current];
  const stroke = common(styles, (s) => s.strokeColor);
  const fillColor = common(styles, (s) => s.fill.color);
  const pattern = common(styles, (s) => s.fill.pattern);
  const width = common(styles, (s) => s.strokeWidth);
  const dash = common(styles, (s) => s.strokeStyle);
  const opacity = common(styles, (s) => s.opacity);
  const anyFill = styles.some((s) => s.fill.color);
  const hasFill = types.some((ty) => SHAPES.includes(ty));
  const hasWidth = types.some((ty) => HAS_WIDTH.includes(ty));
  const hasDash = types.some((ty) => HAS_DASH.includes(ty));
  // A label without a color of its own is drawn in the stroke color: that is its text color here
  const labeled = elements.filter((e) => e.label?.text);
  const ownTextColor = labeled.length > 0 && labeled.every((e) => (e.label!.color ?? e.style.strokeColor) === (labeled[0].label!.color ?? labeled[0].style.strokeColor))
    ? (labeled[0].label!.color ?? labeled[0].style.strokeColor)
    : undefined;

  const opt = (pressed: boolean, label: string, testId: string, onClick: () => void, swatch?: string | null, picture?: React.ReactNode) => (
    <button
      key={testId}
      type="button"
      className={swatch !== undefined ? "swatch" : "opt"}
      aria-pressed={pressed}
      aria-label={label}
      data-tip={label}
      data-testid={testId}
      onClick={onClick}
      style={swatch ? { background: night ? nightColor(swatch) : swatch } : undefined}
    >
      {swatch === undefined ? picture : swatch === null ? "∅" : ""}
    </button>
  );

  const foldable = props.onToggle !== undefined;
  const toggle = foldable && (
    <button type="button" className="style-toggle" aria-expanded={!!props.open} data-testid="style-toggle" onClick={props.onToggle}>
      <span className="style-toggle-swatch" aria-hidden="true" style={{ background: stroke ? (night ? nightColor(stroke) : stroke) : undefined }} />
      {t("style.title")}
    </button>
  );
  const place = props.left === undefined ? undefined : { left: props.left };
  if (foldable && !props.open)
    return (
      <aside className="style-panel folded" aria-label={t("style.title")} data-testid="style-panel" data-tip-zone="" style={place}>
        {toggle}
      </aside>
    );

  // With a row for the text color the two rows of colors look alike: both are named where they can be seen
  const textRow = labeled.length > 0 && !!props.onTextColor;
  const colorLabel = textRow ? "style-label" : "style-label visually-hidden";
  return (
    <aside className="style-panel" aria-label={t("style.title")} data-testid="style-panel" data-tip-zone="" style={place}>
      {toggle}
      <div role="group" aria-label={t("style.stroke")}>
        <span className={colorLabel} aria-hidden="true">{t("style.stroke")}</span>
        <div className="row">
          {STROKES.map((c) =>
            opt(stroke === c.color, `${t("style.stroke")}: ${t(c.key)}`, `style-stroke-${c.color.slice(1)}`, () => onChange({ strokeColor: c.color }), c.color),
          )}
        </div>
      </div>
      {textRow && (
        <div role="group" aria-label={t("style.text")}>
          <span className={colorLabel} aria-hidden="true">{t("style.text")}</span>
          <div className="row">
            {STROKES.map((c) =>
              opt(ownTextColor === c.color, `${t("style.text")}: ${t(c.key)}`, `style-text-${c.color.slice(1)}`, () => props.onTextColor!(c.color), c.color),
            )}
          </div>
        </div>
      )}
      {hasFill && (
        <div role="group" aria-label={t("style.fill")}>
          <span className="style-label visually-hidden">{t("style.fill")}</span>
          <div className="row">
            {FILLS.map((c) =>
              opt(
                fillColor === c.color,
                `${t("style.fill")}: ${t(c.key)}`,
                `style-fill-${c.color ? c.color.slice(1) : "none"}`,
                () => onChange({ fill: { color: c.color } }),
                c.color,
              ),
            )}
          </div>
        </div>
      )}
      {hasFill && anyFill && (
        <div role="group" aria-label={t("style.pattern")}>
          <span className="style-label visually-hidden">{t("style.pattern")}</span>
          <div className="row">
            {PATTERNS.map((p) =>
              opt(pattern === p.value, t(p.key), `style-pattern-${p.value}`, () => onChange({ fill: { pattern: p.value } }), undefined, <Picture kind={p.value} />),
            )}
          </div>
        </div>
      )}
      {hasWidth && (
        <div role="group" aria-label={t("style.width")}>
          <span className="style-label visually-hidden">{t("style.width")}</span>
          <div className="row">
            {WIDTHS.map((w) =>
              opt(width === w.value, t(w.key), `style-width-${w.value}`, () => onChange({ strokeWidth: w.value }), undefined, <Picture kind="width" width={w.value === 1 ? 1.25 : w.value === 2 ? 2.5 : 4.5} />),
            )}
          </div>
        </div>
      )}
      {hasDash && (
        <div role="group" aria-label={t("style.dash")}>
          <span className="style-label visually-hidden">{t("style.dash")}</span>
          <div className="row">
            {DASHES.map((d) =>
              opt(dash === d.value, t(d.key), `style-dash-${d.value}`, () => onChange({ strokeStyle: d.value }), undefined, <Picture kind="dash" dash={d.value} />),
            )}
          </div>
        </div>
      )}
      <div className="field-opacity">
        <label className="style-label visually-hidden" htmlFor="style-opacity">
          {t("style.opacity")}: {Math.round((opacity ?? styles[0].opacity) * 100)} %
        </label>
        <input
          id="style-opacity"
          data-testid="style-opacity"
          type="range"
          min={10}
          max={100}
          step={10}
          value={Math.round((opacity ?? styles[0].opacity) * 100)}
          onChange={(e) => onChange({ opacity: Number(e.target.value) / 100 })}
        />
        <span className="style-value" aria-hidden="true">
          {Math.round((opacity ?? styles[0].opacity) * 100)} %
        </span>
      </div>
    </aside>
  );
}
