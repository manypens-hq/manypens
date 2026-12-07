// Dot grid of the canvas: an alignment aid, not board content. It lies below the elements, follows panning and
// zooming, and is neither saved, sent to others, nor exported. Whether it is shown belongs to the view and applies
// per browser (localStorage); without a choice it is on.
import type { View } from "./viewport";

/** Key in localStorage: "off" when the grid was switched off. */
export const GRID_KEY = "manypens.grid";
/** Distance between the dots at 100 % in board units. */
export const GRID_STEP = 20;
/** On screen the dots are never closer than this (px); below that every second one is dropped. */
export const GRID_MIN_GAP = 14;
const DOT_RADIUS = 1;

export function gridStored(): boolean {
  try {
    return window.localStorage.getItem(GRID_KEY) !== "off";
  } catch {
    return true;
  }
}

export function storeGrid(on: boolean): void {
  try {
    if (on) window.localStorage.removeItem(GRID_KEY);
    else window.localStorage.setItem(GRID_KEY, "off");
  } catch {
    // without storage the choice lasts until the page is reloaded
  }
}

/**
 * Step in board units at this zoom: 20, doubled when zooming out, halved when zooming in, so that the dots are
 * between 14 and 28 px apart on screen. Every level contains the dots of the coarser one, so a dot stays in its
 * place while zooming.
 */
export function gridStep(zoom: number): number {
  if (!(zoom > 0) || !Number.isFinite(zoom)) return GRID_STEP;
  return GRID_STEP * 2 ** Math.ceil(Math.log2(GRID_MIN_GAP / (GRID_STEP * zoom)));
}

/** Draw the dots of the visible area; afterwards ctx has the identity matrix again. */
export function drawGrid(ctx: CanvasRenderingContext2D, view: View, width: number, height: number, dpr: number, color: string): void {
  const step = gridStep(view.zoom);
  const first = (origin: number) => Math.floor(origin / step);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.fillStyle = color;
  ctx.beginPath();
  for (let i = first(view.x); ; i++) {
    const sx = (i * step - view.x) * view.zoom;
    if (sx > width + DOT_RADIUS) break;
    for (let j = first(view.y); ; j++) {
      const sy = (j * step - view.y) * view.zoom;
      if (sy > height + DOT_RADIUS) break;
      ctx.moveTo(sx + DOT_RADIUS, sy);
      ctx.arc(sx, sy, DOT_RADIUS, 0, 2 * Math.PI);
    }
  }
  ctx.fill();
  ctx.setTransform(1, 0, 0, 1, 0, 0);
}
