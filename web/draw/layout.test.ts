// Arrangement of the bars: anchor per direction, snapping in the center, upright at the edge, saved arrangements.
import { describe, expect, it } from "vitest";
import {
  BELOW_HEAD, DEFAULT_LAYOUT, DOCK_EDGE, dockAt, dockOrigin, EDGE, freeSpot, HEAD, NOMINAL, PANEL_GAP, PANELS, panelBoxes, parseLayout, parseSaved,
  PRESETS, SAVED_MAX, sameLayout, schematic, SCHEMATIC_AREA, toolbarVertical, withSaved, type PanelBox,
} from "./board/layout";

const BAR = { width: 116, height: 92 };
const AREA = { width: 1280, height: 704 };

describe("Position of a bar", () => {
  it("is in its usual place without a choice", () => {
    expect(EDGE).toBe(16);
    expect(dockOrigin(DEFAULT_LAYOUT.viewbar, BAR, AREA)).toEqual({ left: 16, top: 704 - 92 - 16 });
    expect(dockOrigin(DEFAULT_LAYOUT.toolbar, NOMINAL.toolbar, AREA)).toEqual({ left: (1280 - 388) / 2, top: 16 });
    expect(dockOrigin(DEFAULT_LAYOUT.participants, NOMINAL.participants, AREA)).toEqual({ left: 1280 - NOMINAL.participants.width - 16, top: 16 });
    expect(dockOrigin(DEFAULT_LAYOUT.tabbar, NOMINAL.tabbar, AREA)).toEqual({ left: (1280 - NOMINAL.tabbar.width) / 2, top: 704 - NOMINAL.tabbar.height - 16 });
  });

  it("keeps the tabs clear of the tools at the bottom", () => {
    const bottom = PRESETS.find((p) => p.id === "toolsBottom")!.layout;
    const boxes = panelBoxes(bottom, NOMINAL, AREA);
    const tools = boxes.find((b) => b.id === "toolbar")!;
    const tabs = boxes.find((b) => b.id === "tabbar")!;
    expect(tabs.x).toBeGreaterThanOrEqual(tools.x + tools.width);
  });

  it("leaves the top left corner to the head of the board, which cannot be moved", () => {
    expect(PANELS).toEqual(["toolbar", "viewbar", "participants", "tabbar"]);
    expect(HEAD).toMatchObject({ left: 16, top: 16, height: 44 });
    expect(BELOW_HEAD).toBe(16 + 44 + 8);
  });

  it("is attached to the nearer edge after moving and stays there when the area grows", () => {
    const dock = dockAt(1100, 40, BAR, AREA);
    expect(dock).toEqual({ h: "end", x: 1280 - 116 - 1100, v: "start", y: 40 });
    expect(dockOrigin(dock, BAR, AREA)).toEqual({ left: 1100, top: 40 });
    expect(dockOrigin(dock, BAR, { width: 1600, height: 900 })).toEqual({ left: 1600 - 116 - 64, top: 40 });
    expect(dockAt(200, 500, BAR, AREA)).toEqual({ h: "start", x: 200, v: "end", y: 704 - 92 - 500 });
  });

  it("snaps near the center and then stays centered", () => {
    const dock = dockAt((1280 - 116) / 2 + 9, (704 - 92) / 2 - 7, BAR, AREA);
    expect(dock).toEqual({ h: "center", x: 0, v: "center", y: 0 });
    expect(dockOrigin(dock, BAR, { width: 1000, height: 600 })).toEqual({ left: (1000 - 116) / 2, top: (600 - 92) / 2 });
    expect(dockAt((1280 - 116) / 2 + 40, 300, BAR, AREA).h).not.toBe("center");
  });

  it("cannot be dragged out of the area and moves inside when the area shrinks", () => {
    expect(dockOrigin(dockAt(-500, -500, BAR, AREA), BAR, AREA)).toEqual({ left: DOCK_EDGE, top: DOCK_EDGE });
    expect(dockOrigin(dockAt(9999, 9999, BAR, AREA), BAR, AREA)).toEqual({ left: 1280 - 116 - DOCK_EDGE, top: 704 - 92 - DOCK_EDGE });
    const small = { width: 300, height: 200 };
    const at = dockOrigin(dockAt(900, 500, BAR, AREA), BAR, small);
    expect(at.left).toBeGreaterThanOrEqual(DOCK_EDGE);
    expect(at.left + BAR.width).toBeLessThanOrEqual(small.width - DOCK_EDGE);
    expect(at.top + BAR.height).toBeLessThanOrEqual(small.height - DOCK_EDGE);
  });
});

describe("Upright toolbar", () => {
  it("at the left or right edge, not in the center and not in a corner", () => {
    expect(toolbarVertical(DEFAULT_LAYOUT.toolbar)).toBe(false);
    expect(toolbarVertical({ h: "start", x: 12, v: "center", y: 0 })).toBe(true);
    expect(toolbarVertical({ h: "end", x: 20, v: "start", y: 200 })).toBe(true);
    expect(toolbarVertical({ h: "start", x: 12, v: "start", y: 12 })).toBe(false);
    expect(toolbarVertical({ h: "end", x: 12, v: "end", y: 12 })).toBe(false);
    expect(toolbarVertical({ h: "start", x: 300, v: "center", y: 0 })).toBe(false);
  });
});

describe("Built-in arrangements", () => {
  const apart = (a: PanelBox, b: PanelBox) => a.x + a.width <= b.x || b.x + b.width <= a.x || a.y + a.height <= b.y || b.y + b.height <= a.y;
  const clear = (boxes: PanelBox[], area: { width: number; height: number }, where: string) => {
    for (const b of boxes) {
      expect(b.x >= 0 && b.y >= 0 && b.x + b.width <= area.width && b.y + b.height <= area.height, `${where} ${b.id}`).toBe(true);
    }
    boxes.forEach((a, i) => boxes.slice(i + 1).forEach((b) => expect(apart(a, b), `${where}: ${a.id} and ${b.id}`).toBe(true)));
  };

  const head: PanelBox = { id: "head", x: HEAD.left, y: HEAD.top, width: HEAD.width, height: HEAD.height };

  it("lie completely on the area, and neither the head nor a bar covers another one, also in a smaller window", () => {
    for (const preset of PRESETS) {
      // In a narrow window the toolbar of the standard arrangement would stand centered next to the head; the editor
      // moves it to the nearest free spot (freeSpot). The other arrangements have to fit there by themselves.
      const areas = [{ width: 1440, height: 864 }, { width: 1920, height: 984 }, ...(preset.id === "standard" ? [] : [{ width: 1280, height: 704 }, { width: 1024, height: 560 }])];
      for (const area of areas) clear([head, ...panelBoxes(preset.layout, NOMINAL, area)], area, `${preset.id} ${area.width}`);
    }
  });

  it("move the toolbar of the standard arrangement off the head in a narrow window", () => {
    const area = { width: 1024, height: 560 };
    const [toolbar] = panelBoxes(DEFAULT_LAYOUT, NOMINAL, area);
    const want = { left: toolbar.x, top: toolbar.y, width: toolbar.width, height: toolbar.height };
    const spot = freeSpot(want, [{ left: head.x, top: head.y, width: head.width, height: head.height }], area);
    const moved = { ...toolbar, x: spot.left, y: spot.top };
    expect(moved.x >= head.x + head.width || moved.y >= head.y + head.height).toBe(true);
  });

  it("are free of overlaps in the diagram too, and two put the toolbar upright", () => {
    for (const preset of PRESETS) clear(schematic(preset.layout), SCHEMATIC_AREA, `diagram ${preset.id}`);
    expect(PRESETS.filter((p) => toolbarVertical(p.layout.toolbar)).map((p) => p.id)).toEqual(["toolsLeft", "toolsRight"]);
  });
});

describe("Saved arrangements", () => {
  it("reads only valid data; whatever is missing is in its usual place", () => {
    expect(sameLayout(parseLayout(null), DEFAULT_LAYOUT)).toBe(true);
    expect(sameLayout(parseLayout("broken"), DEFAULT_LAYOUT)).toBe(true);
    const partly = parseLayout({ toolbar: { h: "end", x: 12, v: "center", y: 0 }, viewbar: { h: "middle", x: 1, v: "end", y: 1 }, menubar: { h: "start", x: -4, v: "start", y: 2 } });
    expect(partly.toolbar).toEqual({ h: "end", x: 12, v: "center", y: 0 });
    expect(partly.viewbar).toEqual(DEFAULT_LAYOUT.viewbar);
    expect(Object.keys(partly)).toEqual([...PANELS]);
  });

  it("move a bar out of the corner of the head: an arrangement from the time the menu could be moved", () => {
    // The menu was moved to the bottom, the toolbar took its place at the top left, and the participants sit at the
    // top a bit further right, beside the head
    const old = {
      menubar: { h: "center", x: 0, v: "end", y: 12 },
      toolbar: { h: "start", x: 12, v: "start", y: 12 },
      viewbar: { h: "start", x: 12, v: "end", y: 12 },
      participants: { h: "start", x: 600, v: "start", y: 12 },
    };
    const layout = parseLayout(old);
    expect(layout.toolbar).toEqual({ h: "start", x: 12, v: "start", y: BELOW_HEAD });
    expect(layout.participants).toEqual(old.participants);
    expect(layout.viewbar).toEqual(old.viewbar);
    const [saved] = parseSaved([{ name: "Before", layout: old }]);
    expect(saved.layout.toolbar.y).toBe(BELOW_HEAD);
    // On the area the toolbar then lies below the head
    const [toolbar] = panelBoxes(layout, NOMINAL, AREA);
    expect(toolbar.y).toBeGreaterThanOrEqual(HEAD.top + HEAD.height);
  });

  it("keeps every name once, overwrites on saving, and holds at most twelve", () => {
    const tools = PRESETS[1].layout;
    let list = withSaved([], "  My place  ", tools);
    expect(list).toEqual([{ name: "My place", layout: tools }]);
    list = withSaved(list, "My place", DEFAULT_LAYOUT);
    expect(list).toHaveLength(1);
    expect(sameLayout(list[0].layout, DEFAULT_LAYOUT)).toBe(true);
    expect(withSaved(list, "   ", tools)).toBe(list);
    for (let i = 0; i < 20; i++) list = withSaved(list, `No ${i}`, tools);
    expect(list).toHaveLength(SAVED_MAX);
    expect(list.at(-1)!.name).toBe("No 19");
    expect(parseSaved([{ name: "A", layout: tools }, { name: "A", layout: tools }, { name: "", layout: tools }, { layout: tools }, 5])).toHaveLength(1);
    expect(parseSaved("nothing")).toEqual([]);
  });
});

describe("A dropped bar covers no other one", () => {
  const area = { width: 1280, height: 704 };
  const viewbar = { left: 12, top: 640, width: 180, height: 52 };

  it("stays where it lies if there is room", () => {
    expect(freeSpot({ left: 600, top: 300, width: 120, height: 36 }, [viewbar], area)).toEqual({ left: 600, top: 300 });
  });

  it("moves next to the covered bar, to the nearest free spot, completely on the area", () => {
    const want = { left: 20, top: 650, width: 120, height: 36 };
    const spot = freeSpot(want, [viewbar], area);
    const r = { ...want, ...spot };
    const apart =
      r.left >= viewbar.left + viewbar.width + PANEL_GAP || r.left + r.width + PANEL_GAP <= viewbar.left ||
      r.top >= viewbar.top + viewbar.height + PANEL_GAP || r.top + r.height + PANEL_GAP <= viewbar.top;
    expect(apart).toBe(true);
    expect(r.top + r.height).toBeLessThanOrEqual(area.height - DOCK_EDGE);
    expect(spot).toEqual({ left: 20, top: 596 }); // above it (54 px) is nearer than to the right of it (180 px)
  });

  it("also avoids several bars", () => {
    const a = { left: 100, top: 100, width: 200, height: 50 };
    const b = { left: 308, top: 100, width: 200, height: 50 };
    const spot = freeSpot({ left: 150, top: 110, width: 120, height: 36 }, [a, b], area);
    expect(spot).toEqual({ left: 150, top: 158 }); // below a (48 px) is nearer than above it (54 px)
  });

  it("keeps its row when asked to and there is room beside the covered bar", () => {
    // The tools at the top center of a narrow area overlap the head at the top left: below the head is nearer (52 px)
    // than beside it (61 px), but in the same row the bars stay level
    const narrow = { width: 960, height: 704 };
    const head = { left: 16, top: 16, width: 323, height: 44 };
    const tools = { left: 286, top: 16, width: 388, height: 44 };
    expect(freeSpot(tools, [head], narrow)).toEqual({ left: 286, top: 68 });
    expect(freeSpot(tools, [head], narrow, PANEL_GAP, true)).toEqual({ left: 347, top: 16 });
  });

  it("leaves its row when there is no room in it", () => {
    const narrow = { width: 700, height: 704 };
    const head = { left: 16, top: 16, width: 323, height: 44 };
    const tools = { left: 156, top: 16, width: 388, height: 44 };
    expect(freeSpot(tools, [head], narrow, PANEL_GAP, true)).toEqual({ left: 156, top: 68 });
  });
});
