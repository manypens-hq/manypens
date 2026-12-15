// Short hint on buttons that show only an icon: name and keyboard shortcut, after a moment instead of after a
// second like the hint of the browser, and in the look of the interface. A button registers with data-tip (text)
// and optionally data-key (keyboard shortcut); aria-label still carries its name for assistive technology.
// A single element at the end of the page shows the hint; the events of the document control it.

const DELAY = 350; // ms until the first hint appears
const WARM = 400; // ms after a hint during which the next one appears at once
const GAP = 8;

let box: HTMLDivElement | null = null;
let anchor: Element | null = null;
let timer = 0;
let lastShown = 0;
/** Clicked hint (data-tip-pin): it stays until a click elsewhere or until Esc is pressed. */
let pinned = false;

function element(): HTMLDivElement {
  if (!box) {
    box = document.createElement("div");
    box.className = "tip";
    box.setAttribute("aria-hidden", "true");
    document.body.appendChild(box);
  }
  return box;
}

function hide(): void {
  pinned = false;
  window.clearTimeout(timer);
  if (anchor && box?.classList.contains("shown")) lastShown = performance.now();
  anchor = null;
  box?.classList.remove("shown");
}

function show(target: Element): void {
  const text = target.getAttribute("data-tip");
  if (!text || !target.isConnected) return;
  const el = element();
  el.textContent = "";
  // longer explanations wrap
  el.classList.toggle("long", text.length > 60);
  const label = document.createElement("span");
  label.textContent = text;
  el.appendChild(label);
  const key = target.getAttribute("data-key");
  if (key) {
    const cap = document.createElement("kbd");
    cap.textContent = key;
    el.appendChild(cap);
  }
  el.classList.add("shown");
  // Position: below the button, otherwise above it; next to it in an upright bar or a column (data-tip-beside). Always completely inside the
  // window. If the button lies in a panel with several rows (data-tip-zone), the hint goes below or above the
  // whole panel, so that it covers no neighbors.
  const r = target.getBoundingClientRect();
  const zone = (target.closest("[data-tip-zone]") ?? target).getBoundingClientRect();
  const w = el.offsetWidth;
  const h = el.offsetHeight;
  let left = r.left + r.width / 2 - w / 2;
  let top = zone.bottom + GAP;
  if (target.closest(".upright, [data-tip-beside]")) {
    top = r.top + r.height / 2 - h / 2;
    left = r.right + GAP + w > window.innerWidth - GAP ? r.left - GAP - w : r.right + GAP;
  } else if (top + h > window.innerHeight - GAP) {
    top = zone.top - GAP - h;
  }
  el.style.left = `${Math.round(Math.min(Math.max(GAP, left), window.innerWidth - w - GAP))}px`;
  el.style.top = `${Math.round(Math.max(GAP, top))}px`;
}

function schedule(target: Element, now: boolean): void {
  if (anchor === target) return;
  hide();
  anchor = target;
  const warm = performance.now() - lastShown < WARM;
  timer = window.setTimeout(() => show(target), now || warm ? 0 : DELAY);
}

const tipOf = (node: EventTarget | null): Element | null => (node instanceof Element ? node.closest("[data-tip]") : null);

/** Once at startup: hints for all buttons with data-tip, including buttons added later. */
export function initTooltips(): void {
  document.addEventListener("pointerover", (e) => {
    if (e.pointerType === "touch") return;
    const target = tipOf(e.target);
    if (pinned) return;
    if (target) schedule(target, false);
    else if (anchor) hide();
  });
  document.addEventListener("pointerdown", hide, true);
  // Explanations (data-tip-pin) also open on a click or tap and then stay
  document.addEventListener("click", (e) => {
    const target = tipOf(e.target);
    if (!target?.hasAttribute("data-tip-pin")) return;
    schedule(target, true);
    pinned = true;
  });
  document.addEventListener("pointerleave", hide);
  document.addEventListener("focusin", (e) => {
    const target = tipOf(e.target);
    if (target && (e.target as Element).matches(":focus-visible")) schedule(target, true);
  });
  document.addEventListener("focusout", () => !pinned && hide());
  document.addEventListener("keydown", (e) => e.key === "Escape" && hide());
  window.addEventListener("scroll", hide, true);
  window.addEventListener("blur", hide);
}
