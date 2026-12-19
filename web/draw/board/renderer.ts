// Draws elements with Canvas 2D. The hand-drawn paths are created once per element and change of shape (cache by
// shapeKey); panning, zooming, and changes of position only draw from the cache. Only what intersects the visible
// area is drawn.
import { elementBox, intersects } from "./geometry";
import { FONT_FAMILY, type BoardElement } from "./model";
import { fitText, generate, shapeKey, textBackground, type Op } from "./shapes";
import { nightColor } from "@manypens/shell";
import { drawGrid } from "./grid";
import type { View } from "./viewport";

type Cached = { key: string; ops: Op[]; paths: (Path2D | null)[] };
/** Color as it is drawn: unchanged or converted for the dark canvas. */
type Tone = (color: string) => string;
const same: Tone = (color) => color;

export class Renderer {
  private cache = new Map<string, Cached>();
  private images = new Map<string, HTMLImageElement>();

  constructor(
    private imageUrl: (imageId: string) => string,
    private requestRedraw: () => void,
  ) {}

  private entry(el: BoardElement): Cached {
    // Wrapped labels depend on the measured widths: drawn again once the font of the board has loaded
    const key = shapeKey(el) + (fontLoaded() ? "" : "|fallback");
    const hit = this.cache.get(el.id);
    if (hit && hit.key === key) return hit;
    const ops = generate(el).map((op) => (op.kind === "text" ? fitText(op, lineWidths) : op));
    const entry = { key, ops, paths: ops.map((op) => (op.kind === "path" ? new Path2D(op.d) : null)) };
    this.cache.set(el.id, entry);
    return entry;
  }

  /** Remove the entries of deleted elements. */
  prune(ids: Set<string>): void {
    for (const id of this.cache.keys()) if (!ids.has(id)) this.cache.delete(id);
  }

  private image(imageId: string): HTMLImageElement | null {
    let img = this.images.get(imageId);
    if (!img) {
      img = new Image();
      img.onload = () => this.requestRedraw();
      img.src = this.imageUrl(imageId);
      this.images.set(imageId, img);
    }
    return img.complete && img.naturalWidth ? img : null;
  }

  /** Load images in advance (PNG export: it draws only once, not again after loading). */
  async loadImages(imageIds: string[]): Promise<void> {
    await Promise.all(imageIds.map((id) => {
      this.image(id);
      const img = this.images.get(id)!;
      return img.complete ? Promise.resolve() : new Promise<void>((resolve) => {
        img.addEventListener("load", () => resolve(), { once: true });
        img.addEventListener("error", () => resolve(), { once: true });
      });
    }));
  }

  /** night: dark color scheme of the interface. Drawing then uses converted colors (nightColor); images stay as
   * they are. grid: color of the dot grid below the elements (grid.ts), without it no grid. Export and comparison
   * images are always drawn light and without a grid. */
  draw(ctx: CanvasRenderingContext2D, els: BoardElement[], view: View, width: number, height: number, dpr: number,
    background: string | null = "#ffffff", night = false, grid: string | null = null): void {
    const tone = night ? nightColor : same;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    if (background) {
      ctx.fillStyle = tone(background);
      ctx.fillRect(0, 0, ctx.canvas.width, ctx.canvas.height);
    } else ctx.clearRect(0, 0, ctx.canvas.width, ctx.canvas.height);
    if (grid) drawGrid(ctx, view, width, height, dpr, grid);
    const visible = { minX: view.x, minY: view.y, maxX: view.x + width / view.zoom, maxY: view.y + height / view.zoom };
    const margin = 20;
    for (const el of els) {
      const b = elementBox(el);
      if (!intersects({ minX: b.minX - margin, minY: b.minY - margin, maxX: b.maxX + margin, maxY: b.maxY + margin }, visible)) continue;
      const k = dpr * view.zoom;
      ctx.setTransform(k, 0, 0, k, (el.x - view.x) * k, (el.y - view.y) * k);
      if (el.angle) {
        ctx.translate(el.width / 2, el.height / 2);
        ctx.rotate(el.angle);
        ctx.translate(-el.width / 2, -el.height / 2);
      }
      ctx.globalAlpha = el.style.opacity;
      try {
        this.drawOps(ctx, this.entry(el), tone);
      } catch {
        // skip a single element that cannot be drawn (foreign data) and keep drawing the others
        this.cache.delete(el.id);
      }
      ctx.globalAlpha = 1;
    }
    ctx.setTransform(1, 0, 0, 1, 0, 0);
  }

  private drawOps(ctx: CanvasRenderingContext2D, entry: Cached, tone: Tone): void {
    entry.ops.forEach((op, i) => {
      switch (op.kind) {
        case "path": {
          const p = entry.paths[i]!;
          if (op.fill) {
            ctx.fillStyle = tone(op.fill);
            ctx.fill(p);
          }
          if (op.stroke) {
            ctx.strokeStyle = tone(op.stroke);
            ctx.lineWidth = op.strokeWidth;
            ctx.setLineDash(op.dash ?? []);
            ctx.lineCap = op.dash ? "round" : "butt";
            ctx.lineJoin = "miter";
            ctx.stroke(p);
            ctx.setLineDash([]);
          }
          break;
        }
        case "text":
          ctx.font = `${op.fontSize}px ${FONT_FAMILY}`;
          if (op.background) {
            const b = textBackground(op, lineWidths(op.lines, op.fontSize));
            ctx.fillStyle = tone(op.background);
            ctx.fillRect(b.x, b.y, b.width, b.height);
          }
          ctx.fillStyle = tone(op.color);
          ctx.textAlign = op.align === "left" ? "start" : op.align === "right" ? "end" : "center";
          // Like SVG dominant-baseline="central": halfway between the ascent and the descent of the font
          ctx.textBaseline = "alphabetic";
          {
            const m = ctx.measureText("Hg");
            const shift = (m.fontBoundingBoxAscent - m.fontBoundingBoxDescent) / 2;
            op.lines.forEach((line, n) => ctx.fillText(line, op.x, op.y + n * op.lineHeight + shift));
          }
          break;
        case "image": {
          const img = this.image(op.imageId);
          if (img) ctx.drawImage(img, 0, 0, op.width, op.height);
          else {
            ctx.fillStyle = tone("#f1f3f5");
            ctx.fillRect(0, 0, op.width, op.height);
          }
          break;
        }
      }
    });
  }
}

/** Width and height of a multi-line text in the font of the board. */
export function measureText(text: string, fontSize: number): { width: number; height: number } {
  const lines = text.split("\n");
  const width = Math.max(1, ...lineWidths(lines, fontSize));
  return { width: Math.ceil(width), height: Math.ceil(lines.length * fontSize * 1.25) };
}

/** The widths of lines of text in the font of the board, as the canvas measures them: to a fraction of a pixel in
 * every browser, as the server measures them (render.py). */
export function lineWidths(lines: string[], fontSize: number): number[] {
  const ctx = measureCtx();
  ctx.font = `${fontSize}px ${FONT_FAMILY}`;
  return lines.map((l) => ctx.measureText(l).width);
}

/** Whether the font of the board is ready: until then the browser measures with a fallback font. */
function fontLoaded(): boolean {
  if (fontReady) return true;
  try {
    fontReady = document.fonts?.check(`20px ${FONT_FAMILY}`) ?? true;
  } catch {
    fontReady = true;
  }
  return fontReady;
}
let fontReady = false;

let mctx: CanvasRenderingContext2D | null = null;
function measureCtx(): CanvasRenderingContext2D {
  if (!mctx) {
    mctx = document.createElement("canvas").getContext("2d")!;
    // Chromium measures with the advance of every glyph rounded to a whole pixel unless the text is laid out
    // geometrically; Firefox measures the exact widths either way.
    mctx.textRendering = "geometricPrecision";
  }
  return mctx;
}
