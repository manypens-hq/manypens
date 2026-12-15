// View of the unbounded canvas: zoom 10 % to 400 %, panning without edges.
// Screen = (board − origin) · zoom. The origin is the board point in the top left corner of the canvas.

export type View = { x: number; y: number; zoom: number };

export const MIN_ZOOM = 0.1;
export const MAX_ZOOM = 4;
export const ZOOM_STEPS = [0.1, 0.25, 0.5, 0.75, 1, 1.5, 2, 3, 4];

/** Largest absolute value of a board coordinate: far beyond any use, yet precise enough for 1/100 unit. */
export const MAX_COORD = 1e9;

export function clampZoom(z: number): number {
  if (!Number.isFinite(z)) return 1;
  return Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, z));
}

export function clampCoord(v: number): number {
  if (!Number.isFinite(v)) return 0;
  return Math.min(MAX_COORD, Math.max(-MAX_COORD, v));
}

/** Every view (a stored one too) lies within the limits. */
export function sanitizeView(v: View): View {
  return { x: clampCoord(v.x), y: clampCoord(v.y), zoom: clampZoom(v.zoom) };
}

export function toBoard(view: View, sx: number, sy: number): [number, number] {
  return [view.x + sx / view.zoom, view.y + sy / view.zoom];
}

export function toScreen(view: View, bx: number, by: number): [number, number] {
  return [(bx - view.x) * view.zoom, (by - view.y) * view.zoom];
}

/** Change the zoom so that the board point under (sx, sy) stays at the same place on screen. */
export function zoomAt(view: View, zoom: number, sx: number, sy: number): View {
  const z = clampZoom(zoom);
  const [bx, by] = toBoard(view, sx, sy);
  return sanitizeView({ zoom: z, x: bx - sx / z, y: by - sy / z });
}

export function stepZoom(zoom: number, dir: 1 | -1): number {
  const eps = 1e-6;
  if (dir > 0) return ZOOM_STEPS.find((s) => s > zoom + eps) ?? MAX_ZOOM;
  return [...ZOOM_STEPS].reverse().find((s) => s < zoom - eps) ?? MIN_ZOOM;
}

/** Zoom factor from a wheel event (Ctrl+wheel, also two-finger zoom on the trackpad). */
export function wheelZoom(zoom: number, deltaY: number, deltaMode: number): number {
  const dy = deltaMode === 1 ? deltaY * 16 : deltaY;
  return clampZoom(zoom * Math.exp(-dy * 0.002));
}

export function pan(view: View, dsx: number, dsy: number): View {
  return sanitizeView({ ...view, x: view.x - dsx / view.zoom, y: view.y - dsy / view.zoom });
}

export type Box = { minX: number; minY: number; maxX: number; maxY: number };

export type Insets = { top: number; right: number; bottom: number; left: number };
export const NO_INSETS: Insets = { top: 0, right: 0, bottom: 0, left: 0 };

/** View that shows the box completely in the freely visible area (canvas without the bars floating above it,
 * `insets` in screen pixels), at most 100 %. If the content is larger even at 10 %, it shows the center of the
 * content at 10 %. */
export function fitView(box: Box | null, width: number, height: number, pad = 40, insets: Insets = NO_INSETS): View {
  if (!box) return { x: -width / 2, y: -height / 2, zoom: 1 };
  const freeW = Math.max(1, width - insets.left - insets.right);
  const freeH = Math.max(1, height - insets.top - insets.bottom);
  const bw = Math.max(1, box.maxX - box.minX);
  const bh = Math.max(1, box.maxY - box.minY);
  const zoom = clampZoom(Math.min(1, (freeW - 2 * pad) / bw, (freeH - 2 * pad) / bh));
  const cx = (box.minX + box.maxX) / 2;
  const cy = (box.minY + box.maxY) / 2;
  // center of the content onto the center of the free area
  const sx = insets.left + freeW / 2;
  const sy = insets.top + freeH / 2;
  return sanitizeView({ zoom, x: cx - sx / zoom, y: cy - sy / zoom });
}

/** Zoom to a fixed value around the center of the canvas. */
export function zoomCenter(view: View, zoom: number, width: number, height: number): View {
  return zoomAt(view, zoom, width / 2, height / 2);
}

export function formatZoom(zoom: number): string {
  return `${Math.round(zoom * 100)} %`;
}

/** Move the view up or down so that a box on screen (its top and bottom, in canvas pixels) lies inside the visible
 *  band from visTop to visBottom, with a margin. If the box is higher than the band, its top stays visible: that is
 *  where one reads and types. Used when the on-screen keyboard covers the lower part of the canvas. */
export function revealView(view: View, top: number, bottom: number, visTop: number, visBottom: number, margin = 16): View {
  let dy = 0;
  if (bottom + margin > visBottom) dy = bottom + margin - visBottom;
  if (top - dy - margin < visTop) dy = top - margin - visTop;
  if (dy === 0) return view;
  return sanitizeView({ ...view, y: view.y + dy / view.zoom });
}
