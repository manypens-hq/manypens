// A choice of one value from a short list: a button that shows the chosen value with a chevron, and below it a list
// in the look of the menus of the shell, with a check mark at the chosen entry. It replaces the select element of the
// browser, whose list each system draws in its own way.
//
// Accessible as the select-only combobox of WAI-ARIA: the button has the role combobox and keeps the focus; the list
// is a listbox of options, and the entry under the keyboard is its active descendant. Closed, Arrow Down, Arrow Up,
// Enter, Space, Home, End, and typing open the list; open, the arrow keys, Home, End, Page Up, and Page Down move,
// typing jumps to the next entry that starts with the letters typed, Enter and Space choose, and Escape or Tab close
// the list without a change. A click elsewhere closes it as well. A <label for> names the button, as it names a
// select element; with `name` a hidden input carries the value in a form.
import { useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent } from "react";
import { Icon } from "./icons";

export type SelectOption<V extends string = string> = {
  value: V;
  label: string;
  /** The language of the label, when it differs from that of the page (the names of the languages). */
  lang?: string;
  disabled?: boolean;
};

export type SelectProps<V extends string = string> = {
  /** The id of the button, for a <label for> and for tests. */
  id?: string;
  value: V;
  options: SelectOption<V>[];
  /** Called with the new value when a person chooses another entry; choosing the same one calls nothing. */
  onChange: (value: V) => void;
  /** The name of the button for screen readers, where no label names it. */
  label?: string;
  /** The ids of elements that describe the choice (a hint below the field). */
  describedBy?: string;
  /** The name of a hidden input that carries the value in a form. */
  name?: string;
  disabled?: boolean;
  /** A class of the button, for the size of the place it is in. */
  className?: string;
  testId?: string;
};

/** How long the letters typed are kept as one search (milliseconds), as in the select element of the browsers. */
const TYPEAHEAD_MS = 700;
/** How many entries Page Up and Page Down move. */
const PAGE = 10;
/** The room kept free between the list and the edge of the window (px). */
const MARGIN = 8;
/** The room between the button and the list (px). */
const GAP = 6;

/** The index of the entry to move to when the letters `typed` were typed and `from` is active: the next enabled entry
 * after it whose label starts with them, from the top again after the end. One letter typed again and again goes
 * through the entries that start with it. -1 when none matches. */
export function typeaheadMatch(labels: readonly string[], enabled: readonly boolean[], typed: string, from: number): number {
  const text = typed.toLocaleLowerCase();
  if (!text) return -1;
  const repeated = [...text].every((c) => c === text[0]);
  const starts = (i: number, prefix: string) => enabled[i] && labels[i].trim().toLocaleLowerCase().startsWith(prefix);
  const n = labels.length;
  /** The first index of `prefix` from `start` on, from the top again after the end; -1 if none. */
  const find = (prefix: string, start: number) => {
    for (let k = 0; k < n; k++) {
      const i = (start + k) % n;
      if (starts(i, prefix)) return i;
    }
    return -1;
  };
  // Without an active entry the search starts at the top. A search that goes on with more letters may stay on the
  // active entry; a new one starts after it.
  const stay = text.length > 1 && !repeated;
  const start = from < 0 ? 0 : stay ? from : from + 1;
  const found = find(text, start);
  if (found >= 0 || !repeated || text.length === 1) return found;
  return find(text[0], from < 0 ? 0 : from + 1);
}

type Place = {
  top: number;
  left: number;
  minWidth: number;
  maxHeight: number;
  above: boolean;
  /** Where the corner of the containing block of the list lies in the window. */
  corner: { top: number; left: number };
};

/** Where the list goes: below the button, or above it where the window has more room there; at the start of the
 * button, or as far left as it must to stay in the window; as high as its entries, or scrolling within the room
 * there is. The corner of the containing block of the list is where the list lies, less the offsets it was given,
 * so that a containing block other than the window (an ancestor with a transform, such as a dialog that is still
 * opening) moves it no further. While the opening animation of the list itself moves it, the corner measured before
 * is kept. */
function placeList(button: HTMLElement, list: HTMLElement, current: Place | null): Place {
  const b = button.getBoundingClientRect();
  const rect = list.getBoundingClientRect();
  const moving = current !== null && (list.getAnimations?.().length ?? 0) > 0;
  const origin = moving ? current.corner : { top: rect.top - (current?.top ?? 0), left: rect.left - (current?.left ?? 0) };
  const width = Math.max(list.offsetWidth, b.width);
  // The height of all entries with the border of the list, also where it is cut to the room there is
  const height = list.scrollHeight + list.offsetHeight - list.clientHeight;
  const below = window.innerHeight - b.bottom - GAP - MARGIN;
  const aboveRoom = b.top - GAP - MARGIN;
  const above = height > below && aboveRoom > below;
  const maxHeight = Math.max(0, Math.floor(above ? aboveRoom : below));
  const shown = Math.min(height, maxHeight);
  const left = Math.max(MARGIN, Math.min(b.left, window.innerWidth - MARGIN - width));
  const top = above ? b.top - GAP - shown : b.bottom + GAP;
  return { top: top - origin.top, left: left - origin.left, minWidth: b.width, maxHeight, above, corner: origin };
}

export function Select<V extends string = string>(props: SelectProps<V>) {
  const { value, options, onChange, disabled, testId } = props;
  const ownId = useId();
  const id = props.id ?? `select-${ownId}`;
  const listId = `${id}-list`;
  const optionId = (i: number) => `${id}-option-${i}`;
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const [place, setPlace] = useState<Place | null>(null);
  // Counts the scrolling and resizing while the list is open, so that it is placed again
  const [moved, setMoved] = useState(0);
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const typed = useRef({ text: "", at: 0 });

  const chosen = options.findIndex((o) => o.value === value);
  const enabled = options.map((o) => !o.disabled);
  const firstEnabled = enabled.indexOf(true);
  const lastEnabled = enabled.lastIndexOf(true);

  /** The nearest enabled entry from `i` in the direction `step` (1 or -1), within the list; `stay` if there is none. */
  const nearest = (i: number, step: 1 | -1, stay: number) => {
    for (let k = i; k >= 0 && k < options.length; k += step) if (enabled[k]) return k;
    return stay;
  };

  const show = (at: number) => {
    setActive(at);
    setOpen(true);
  };
  const close = () => {
    setOpen(false);
    setPlace(null);
  };
  const choose = (i: number) => {
    close();
    const option = options[i];
    if (option && !option.disabled && option.value !== value) onChange(option.value);
  };

  // A click outside closes the list without a change
  useEffect(() => {
    if (!open) return;
    // A press on a label of the button is no press outside: it keeps the focus on the button (no blur that closes
    // the list), and the click of the label reaches the button and closes the list there
    const onLabel = (target: Node) => [...(button.current?.labels ?? [])].some((l) => l.contains(target));
    const outside = (e: PointerEvent) => {
      const target = e.target as Node;
      if (!root.current?.contains(target) && !onLabel(target)) close();
    };
    const keepFocus = (e: MouseEvent) => {
      if (onLabel(e.target as Node)) e.preventDefault();
    };
    window.addEventListener("pointerdown", outside, true);
    window.addEventListener("mousedown", keepFocus, true);
    return () => {
      window.removeEventListener("pointerdown", outside, true);
      window.removeEventListener("mousedown", keepFocus, true);
    };
  }, [open]);

  // The list lies over the page (position: fixed), so that a dialog or a table that scrolls does not cut it off
  useLayoutEffect(() => {
    if (!open || !button.current || !list.current) return;
    setPlace((current) => placeList(button.current!, list.current!, current));
  }, [open, moved]);
  useEffect(() => {
    if (!open) return;
    const again = (e: Event) => {
      if (e.target !== list.current) setMoved((n) => n + 1);
    };
    // The end of an animation (of the list, or of a dialog that was still opening) can move the corner as well
    const settled = () => setMoved((n) => n + 1);
    window.addEventListener("scroll", again, true);
    window.addEventListener("resize", again);
    window.addEventListener("animationend", settled, true);
    return () => {
      window.removeEventListener("scroll", again, true);
      window.removeEventListener("resize", again);
      window.removeEventListener("animationend", settled, true);
    };
  }, [open]);

  // The active entry stays in view
  useEffect(() => {
    if (open && active >= 0) document.getElementById(optionId(active))?.scrollIntoView({ block: "nearest" });
  }, [open, active, place]);

  /** Typing: the letters typed within a short time form one search. */
  const search = (key: string) => {
    const now = Date.now();
    const text = now - typed.current.at > TYPEAHEAD_MS ? key : typed.current.text + key;
    typed.current = { text, at: now };
    return typeaheadMatch(
      options.map((o) => o.label),
      enabled,
      text,
      open ? active : chosen,
    );
  };

  const onKeyDown = (e: KeyboardEvent<HTMLButtonElement>) => {
    if (disabled) return;
    const key = e.key;
    const printable = key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey;
    // A space within a search is part of it ("New York"), not a choice
    const searching = Date.now() - typed.current.at <= TYPEAHEAD_MS && typed.current.text !== "";
    if (!open) {
      const from = chosen >= 0 ? chosen : firstEnabled;
      if (key === "ArrowDown" || key === "ArrowUp" || key === "Enter" || (key === " " && !searching)) show(from);
      else if (key === "Home") show(firstEnabled);
      else if (key === "End") show(lastEnabled);
      else if (printable) {
        const found = search(key);
        show(found >= 0 ? found : from);
      } else return;
      e.preventDefault();
      return;
    }
    if (key === "ArrowDown") setActive(active < 0 ? firstEnabled : nearest(active + 1, 1, active));
    else if (key === "ArrowUp") {
      // Alt with Arrow Up chooses the active entry and closes the list, as in the select element
      if (e.altKey) choose(active);
      else setActive(active < 0 ? lastEnabled : nearest(active - 1, -1, active));
    } else if (key === "Home") setActive(firstEnabled);
    else if (key === "End") setActive(lastEnabled);
    else if (key === "PageDown") setActive(nearest(Math.min(active + PAGE, lastEnabled), -1, active));
    else if (key === "PageUp") setActive(nearest(Math.max(active - PAGE, firstEnabled), 1, active));
    else if (key === "Enter" || (key === " " && !searching)) choose(active);
    else if (key === "Escape") {
      close();
      // Escape that closes the list closes nothing else (a dialog around it stays open)
      e.stopPropagation();
    } else if (key === "Tab") {
      close();
      return;
    } else if (printable) {
      const found = search(key);
      if (found >= 0) setActive(found);
    } else return;
    e.preventDefault();
  };

  const current = options[chosen];
  const listStyle: CSSProperties | undefined = place
    ? { top: place.top, left: place.left, minWidth: place.minWidth, maxHeight: place.maxHeight }
    : undefined;
  const classes = ["select-list", place?.above ? "above" : "", place ? "" : "measuring"].filter(Boolean).join(" ");
  return (
    <div className="select" ref={root}>
      <button
        ref={button}
        id={id}
        type="button"
        role="combobox"
        className={props.className ? `select-button ${props.className}` : "select-button"}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={listId}
        aria-activedescendant={open && active >= 0 ? optionId(active) : undefined}
        aria-label={props.label}
        aria-describedby={props.describedBy}
        disabled={disabled}
        data-value={value}
        data-testid={testId}
        onClick={() => (open ? close() : show(chosen >= 0 ? chosen : firstEnabled))}
        onKeyDown={onKeyDown}
        onBlur={(e) => {
          // The focus left the button for another place (not for the list, which takes no focus)
          if (open && !root.current?.contains(e.relatedTarget as Node)) close();
        }}
      >
        <span className="select-value" lang={current?.lang}>
          {current?.label ?? ""}
        </span>
        <Icon name="chevronDown" size={16} className="select-chevron" />
      </button>
      {props.name !== undefined && <input type="hidden" name={props.name} value={value} />}
      <div
        ref={list}
        id={listId}
        role="listbox"
        className={classes}
        style={listStyle}
        hidden={!open}
        aria-labelledby={id}
        tabIndex={-1}
        // The focus stays on the button: a press on the list does not move it
        onMouseDown={(e) => e.preventDefault()}
      >
        {open &&
          options.map((o, i) => (
            <div
              key={o.value}
              id={optionId(i)}
              role="option"
              className={i === active ? "select-option active" : "select-option"}
              aria-selected={i === chosen}
              aria-disabled={o.disabled || undefined}
              lang={o.lang}
              data-value={o.value}
              data-testid={testId ? `${testId}-option` : undefined}
              onPointerMove={() => {
                if (!o.disabled && i !== active) setActive(i);
              }}
              onClick={() => {
                if (o.disabled) return;
                choose(i);
                button.current?.focus();
              }}
            >
              <Icon name="check" size={15} className="select-check" />
              <span className="select-option-label">{o.label}</span>
            </div>
          ))}
      </div>
    </div>
  );
}
