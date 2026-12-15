// Input from fingers and pens: the size of the targets per kind of pointer, telling a tap from a drag, and the view of
// a two-finger gesture (pinch and pan in one).
import { clampZoom, sanitizeView, toBoard, type View } from "./viewport";

/** The kinds of pointer the editor tells apart; an unknown pointerType counts as a mouse. */
export type PointerKind = "mouse" | "pen" | "touch";

export function pointerKind(pointerType: string): PointerKind {
  return pointerType === "touch" || pointerType === "pen" ? pointerType : "mouse";
}

/** Radius in screen pixels within which a press hits a handle (corner, rotation, arrow end). A fingertip covers
 * far more than a mouse pointer and lands less precisely; a pen tip lies in between. */
const HANDLE_REACH: Record<PointerKind, number> = { mouse: 8, pen: 12, touch: 20 };

/** Distance in screen pixels a pressed pointer has to travel before the press counts as a drag. A resting finger
 * moves a few pixels by itself; with the mouse threshold every tap would become a tiny drag. */
const DRAG_DISTANCE: Record<PointerKind, number> = { mouse: 4, pen: 6, touch: 10 };

/** How far from a handle a press grabs it. `size` is the size of the selected element on screen (the shorter side of
 * a shape, the length of an arrow): on a small element the wide reach of a finger would cover the whole element, and
 * a press on it would always grab a handle instead of moving it. The reach then shrinks to a third of the size, but
 * never below the reach of the mouse, which stays as it is. */
export function handleReach(kind: PointerKind, size = Infinity): number {
  const mouse = HANDLE_REACH.mouse;
  return Math.min(HANDLE_REACH[kind], Math.max(mouse, size / 3));
}

export function dragDistance(kind: PointerKind): number {
  return DRAG_DISTANCE[kind];
}

/** Whether a press that went from `from` to `to` (screen pixels) is still a tap. */
export function isTap(kind: PointerKind, from: readonly [number, number], to: readonly [number, number]): boolean {
  return Math.hypot(to[0] - from[0], to[1] - from[1]) < DRAG_DISTANCE[kind];
}

/** How long after the pen leaves the surface a finger still counts as the resting hand of the writer (ms). */
export const PALM_WINDOW = 600;

/** Whether a single finger that touches the canvas now may draw or select. While a pen is on the surface, or was
 * lifted only a moment ago, a lone finger is the hand resting on the screen and must not leave marks. */
export function fingerMayDraw(now: number, penDown: boolean, penLiftedAt: number | null): boolean {
  if (penDown) return false;
  return penLiftedAt === null || now - penLiftedAt >= PALM_WINDOW;
}

export type Point = readonly [number, number];

/** The view during a two-finger gesture. `start` is the view when both fingers were down at `a0` and `b0` (screen
 * pixels); the fingers are now at `a1` and `b1`. The zoom changes with the distance between the fingers, and the
 * board point that lay under the middle between them stays under the middle: spreading zooms in around that point,
 * moving both fingers alike pans, and both happen together. */
export function pinchView(start: View, a0: Point, b0: Point, a1: Point, b1: Point): View {
  const d0 = Math.hypot(b0[0] - a0[0], b0[1] - a0[1]);
  const d1 = Math.hypot(b1[0] - a1[0], b1[1] - a1[1]);
  // Fingers that land on the same spot give no scale; the gesture then only pans
  const zoom = clampZoom(d0 > 0 && d1 > 0 ? start.zoom * (d1 / d0) : start.zoom);
  const [bx, by] = toBoard(start, (a0[0] + b0[0]) / 2, (a0[1] + b0[1]) / 2);
  const mx = (a1[0] + b1[0]) / 2;
  const my = (a1[1] + b1[1]) / 2;
  return sanitizeView({ zoom, x: bx - mx / zoom, y: by - my / zoom });
}
