// Line icons of the interface: one set, 24 px grid, stroke width 1.75, round caps like the strokes of the brand.
// Purely decorative (aria-hidden); the buttons carry the labels themselves.
// Every icon is a list of paths (d attribute); rectangles and ellipses are written as arcs.
const rect = (x: number, y: number, w: number, h: number, r: number) =>
  `M${x + r} ${y}h${w - 2 * r}a${r} ${r} 0 0 1 ${r} ${r}v${h - 2 * r}a${r} ${r} 0 0 1-${r} ${r}h-${w - 2 * r}a${r} ${r} 0 0 1-${r}-${r}v-${h - 2 * r}a${r} ${r} 0 0 1 ${r}-${r}Z`;
const ellipse = (cx: number, cy: number, rx: number, ry: number) =>
  `M${cx - rx} ${cy}a${rx} ${ry} 0 1 0 ${2 * rx} 0a${rx} ${ry} 0 1 0-${2 * rx} 0Z`;

const PATHS = {
  select: ["M6 3.5 18.5 12l-5.6 1.4L10.2 19 6 3.5Z"],
  hand: [
    "M8 13V6.5a1.5 1.5 0 0 1 3 0V12",
    "M11 11.5V5a1.5 1.5 0 0 1 3 0v6.5",
    "M14 11.5V6.5a1.5 1.5 0 0 1 3 0V14c0 3.9-2.6 6.5-6 6.5-2.4 0-3.9-1-5.2-3L4.2 15a1.5 1.5 0 0 1 2.4-1.8L8 15",
  ],
  rectangle: [rect(4, 6, 16, 12, 2)],
  ellipse: [ellipse(12, 12, 8.5, 7)],
  diamond: ["M12 3.5 20.5 12 12 20.5 3.5 12 12 3.5Z"],
  line: ["M5 19 19 5"],
  arrow: ["M5 19 19 5", "M10 5h9v9"],
  freehand: ["M15.5 4.5a2.1 2.1 0 0 1 3 3L8 18l-4 1 1-4L15.5 4.5Z", "M13.5 6.5l3 3"],
  text: ["M5 6.5V5h14v1.5", "M12 5v14", "M9.5 19h5"],
  image: [rect(3.5, 5, 17, 14, 2), ellipse(9, 10, 1.6, 1.6), "m20.5 15.5-4.2-4.2a1.5 1.5 0 0 0-2.1 0L6 19"],
  minus: ["M6 12h12"],
  plus: ["M6 12h12", "M12 6v12"],
  shapes: [rect(3.5, 9.5, 11, 11, 2), "M9.5 9.5a5.5 5.5 0 1 1 5 5"],
  chevronRight: ["m9.5 6 6 6-6 6"],
  info: [ellipse(12, 12, 8.5, 8.5), "M12 11.5v4.5", "M12 8h.01"],
  eye: ["M2.5 12s3.4-6.5 9.5-6.5S21.5 12 21.5 12s-3.4 6.5-9.5 6.5S2.5 12 2.5 12Z", ellipse(12, 12, 2.8, 2.8)],
  eyeOff: ["M2.5 12s3.4-6.5 9.5-6.5S21.5 12 21.5 12s-3.4 6.5-9.5 6.5S2.5 12 2.5 12Z", ellipse(12, 12, 2.8, 2.8), "M4.5 4.5 19.5 19.5"],
  grid: [6, 12, 18].flatMap((y) => [6, 12, 18].map((x) => ellipse(x, y, 0.5, 0.5))),
  // Layout of the bars: an area with one bar at the top and one at the edge
  layout: [rect(3.5, 4.5, 17, 15, 2.5), "M3.5 9.5h17", "M9.5 9.5v10"],
  // Zoom to content: four corners of a frame
  fit: ["M4 9V6.5A2.5 2.5 0 0 1 6.5 4H9", "M15 4h2.5A2.5 2.5 0 0 1 20 6.5V9", "M20 15v2.5a2.5 2.5 0 0 1-2.5 2.5H15", "M9 20H6.5A2.5 2.5 0 0 1 4 17.5V15"],
  // Reset zoom: 1:1
  actualSize: ["M4.5 8.5 7.5 6v12", "M12 9.5h.01", "M12 14.5h.01", "M15.5 8.5 18.5 6v12"],
  share: ["M10 13.5a3.5 3.5 0 0 0 5 0l3-3a3.5 3.5 0 0 0-5-5l-1 1", "M14 10.5a3.5 3.5 0 0 0-5 0l-3 3a3.5 3.5 0 0 0 5 5l1-1"],
  // The parts of the shell: navigation, menus, dialogs
  more: [ellipse(5.5, 12, 0.6, 0.6), ellipse(12, 12, 0.6, 0.6), ellipse(18.5, 12, 0.6, 0.6)],
  chevronDown: ["m6 9.5 6 6 6-6"],
  chevronsUpDown: ["m8 9 4-4 4 4", "m8 15 4 4 4-4"],
  arrowLeft: ["M19 12H5", "m11 6-6 6 6 6"],
  check: ["m5 12.5 4.5 4.5L19 7.5"],
  close: ["M6.5 6.5l11 11", "M17.5 6.5l-11 11"],
  search: [ellipse(10.5, 10.5, 6, 6), "m15 15 5 5"],
  menu: ["M4.5 7h15", "M4.5 12h15", "M4.5 17h15"],
  // The boards as cards, and a file to upload (import)
  layoutGrid: [rect(4, 4, 7, 7, 1.5), rect(13, 4, 7, 7, 1.5), rect(13, 13, 7, 7, 1.5), rect(4, 13, 7, 7, 1.5)],
  folder: ["M3.5 7.5a2 2 0 0 1 2-2h3.8a2 2 0 0 1 1.6.8l1.2 1.7h6.4a2 2 0 0 1 2 2v7.5a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2Z"],
  fileUp: ["M14 3.5H7a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8.5Z", "M14 3.5v5h5", "M12 17.5v-6", "m9.5 14 2.5-2.5 2.5 2.5"],
  list: ["M9 7h11", "M9 12h11", "M9 17h11", "M4.5 7h.01", "M4.5 12h.01", "M4.5 17h.01"],
  // The side bar folded and unfolded: a frame with a narrow column on the left
  sidebar: [rect(3.5, 4.5, 17, 15, 2.5), "M9.5 4.5v15"],
  users: [ellipse(9, 8.5, 3.5, 3.5), "M3 19.5c.6-3.2 2.9-5 6-5s5.4 1.8 6 5", "M15.5 5.3a3.5 3.5 0 0 1 0 6.4", "M17.5 14.8c1.9.6 3.1 2.2 3.5 4.7"],
  key: [ellipse(8, 15.5, 4, 4), "m10.9 12.6 8.6-8.6", "m16.5 7 2.5 2.5", "m14.5 9 2 2"],
  // The action log: a sheet with lines of text
  log: ["M7 3.5h8.5L19 7v13.5H7Z", "M15.5 3.5V7H19", "M10 11h6", "M10 14.5h6", "M10 18h3.5", "M7 7.5H5v13h2"],
  shield: ["M12 3.5 19 6v5.5c0 4.4-3 7.7-7 9-4-1.3-7-4.6-7-9V6l7-2.5Z"],
  settings: [
    ellipse(12, 12, 3, 3),
    ellipse(12, 12, 7, 7),
    "M12 3v2", "M12 19v2", "M3 12h2", "M19 12h2", "m5.6 5.6 1.4 1.4", "m17 17 1.4 1.4", "m5.6 18.4 1.4-1.4", "m17 7 1.4-1.4",
  ],
  logOut: ["M14 4.5H7.5a2 2 0 0 0-2 2v11a2 2 0 0 0 2 2H14", "M10.5 12H20", "m16.5 8.5 3.5 3.5-3.5 3.5"],
  // The tools: Draw (a pen nib), Projects (a board of columns), and a neutral sign for a tool without an icon
  pen: ["M12 3.5 18 10l-2 6.5H8L6 10l6-6.5Z", "M12 3.5v7.5", ellipse(12, 12, 1, 1), "M8 16.5V20h8v-3.5"],
  kanban: [rect(3.5, 3.5, 17, 17, 2.5), "M8.5 7.5v7", "M12 7.5v4", "M15.5 7.5v9"],
  tool: [rect(4, 4, 7, 7, 1.5), rect(13, 4, 7, 7, 1.5), rect(4, 13, 7, 7, 1.5), rect(13, 13, 7, 7, 1.5)],
};

/** Whether a name is that of an icon of this set (a tool names its icon in its manifest, as a string). */
export function isIconName(name: unknown): name is IconName {
  return typeof name === "string" && Object.prototype.hasOwnProperty.call(PATHS, name);
}

export type IconName = keyof typeof PATHS;

export function Icon(props: { name: IconName; size?: number; className?: string }) {
  const size = props.size ?? 18;
  return (
    <svg
      className={props.className ? `icon ${props.className}` : "icon"}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.75}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {PATHS[props.name].map((d) => (
        <path key={d} d={d} />
      ))}
    </svg>
  );
}
