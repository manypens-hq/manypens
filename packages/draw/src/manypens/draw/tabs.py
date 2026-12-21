"""Tabs (pages) of a board: several pages in one board, like the sheets of a spreadsheet.

The tabs live in the Yjs document of the board, next to its elements, so that the realtime channel,
undo in the editor, copies, the saved state of the demo workspace, and compaction carry them like
any other content:

- the root map `tabs` holds one Y.Map per tab, under the ID of the tab, with its `name` and its
  `order` (a number; the tabs are shown by order, then by ID);
- every element names its tab in its field `tab`.

A board whose `tabs` is empty has exactly one tab, MAIN, the way every board was before tabs
existed: its elements carry no `tab`. An element belongs to the tab its `tab` names; an element
without `tab` belongs to MAIN, and one whose tab does not exist (deleted while another client still
drew on it) belongs to the first tab, so that nothing drawn becomes invisible. The editor writes the
entry of MAIN only when a second tab is created; it is then the first tab, named like the first tab
of the editor in its language. The server names it the same way, in the language of the account
that makes the change (first_name).

The IDs of tabs are MAIN or a UUID (`$defs.tabId` of the schema). At most MAX_TABS tabs, names of
1 to NAME_MAX characters (not unique). The limit of elements stays one for the whole board.
"""

import math
import re
import uuid
from dataclasses import dataclass
from functools import cache

from pycrdt import Doc, Map

from manypens.core.texts import Language, language_or_default

from .limits import schema

ROOT = "tabs"
MAIN = "main"
FIELDS = ("name", "order")
# The name of the first tab where nothing else names it: a board without tabs of its own, or one
# whose first tab gets its entry from the server, per language of the interface (the texts
# tabs.first of the editor, web/draw/locales)
FIRST_NAMES: dict[Language, str] = {"en": "Page 1", "de": "Seite 1"}
FIRST_NAME = FIRST_NAMES["en"]


def first_name(language: str | None) -> str:
    """The name of the first tab in the language (English for an unknown or missing one)."""
    return FIRST_NAMES[language_or_default(language)]


@cache
def max_tabs() -> int:
    """The most tabs a board may have (`tabs.maxItems` of the schema)."""
    return schema()["properties"]["tabs"]["maxItems"]


@cache
def name_max() -> int:
    """The longest name of a tab (`$defs.tab.name.maxLength` of the schema)."""
    return schema()["$defs"]["tab"]["properties"]["name"]["maxLength"]


@cache
def _id_pattern() -> re.Pattern:
    return re.compile(schema()["$defs"]["tabId"]["pattern"])


def valid_id(value: object) -> bool:
    """Is `value` the ID of a tab as the format allows it (MAIN or a UUID)?"""
    return isinstance(value, str) and _id_pattern().fullmatch(value) is not None


def trimmed(value: str) -> str:
    """`value` without white space at its ends, the way the editor trims a tab name: str.strip and
    also the byte order mark, which JavaScript counts as white space and Python does not."""
    while value != (value := value.strip().strip("\ufeff")):
        pass
    return value


def valid_name(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= name_max() and bool(trimmed(value))


@dataclass(frozen=True)
class Tab:
    id: str
    name: str
    order: float

    def json(self) -> dict:
        return {"id": self.id, "name": self.name}


IMPLICIT = (Tab(MAIN, FIRST_NAME, 0),)


def localized(board_tabs: list[Tab], language: str | None) -> list[Tab]:
    """The tabs as an account of the language reads them: the one implicit tab of a board without
    tabs of its own named in that language. A board whose only entry is the implicit tab as it was
    written in English is the same board (a copy leaves that entry out as well)."""
    if board_tabs == list(IMPLICIT):
        return [Tab(MAIN, first_name(language), 0)]
    return board_tabs


def entry_error(tab_id: object, value: object) -> str | None:
    """Why an entry of the root `tabs` does not match the layout of the editor, or None: one Y.Map
    per tab under a valid ID, with exactly a valid `name` and a finite `order`."""
    if not valid_id(tab_id):
        return "tab id"
    if isinstance(value, Map):
        value = {k: value[k] for k in list(value.keys())}
    if not isinstance(value, dict):
        return "tab is not a Y.Map"
    if set(value) != set(FIELDS):
        return "tab fields"
    if not valid_name(value["name"]):
        return "tab name"
    order = value["order"]
    if (
        not isinstance(order, (int, float))
        or isinstance(order, bool)
        or not math.isfinite(float(order))
    ):
        return "tab order"
    return None


def from_raw(raw: object) -> list[Tab]:
    """The tabs in their order, from the root `tabs` as Python values (Map.to_py()). An entry that
    does not match the layout is left out; without any, the one implicit tab MAIN."""
    out = []
    for tab_id, value in raw.items() if isinstance(raw, dict) else ():
        if entry_error(tab_id, value) is None:
            out.append(Tab(tab_id, value["name"], float(value["order"])))
    out.sort(key=lambda t: (t.order, t.id))
    return out or list(IMPLICIT)


def raw_tabs(doc: Doc) -> dict:
    return doc.get(ROOT, type=Map).to_py() if ROOT in doc else {}


def of(doc: Doc) -> list[Tab]:
    """The tabs of the document, in their order."""
    return from_raw(raw_tabs(doc))


def tab_of(raw_element: object, ids: set[str] | dict, first: str) -> str:
    """The tab an element is on, among the tabs `ids` whose first is `first`."""
    named = raw_element.get("tab", MAIN) if isinstance(raw_element, dict) else MAIN
    return named if isinstance(named, str) and named in ids else first


def split(raw_elements: dict, tabs: list[Tab]) -> dict[str, dict]:
    """The raw elements (id -> raw values) per tab, for every tab (possibly empty)."""
    out: dict[str, dict] = {t.id: {} for t in tabs}
    first = tabs[0].id
    for eid, raw in raw_elements.items():
        out[tab_of(raw, out, first)][eid] = raw
    return out


class TabError(ValueError):
    """A change of tabs that is not possible; `code` names the reason (not_found, invalid_name,
    too_many_tabs, last_tab, and suggestion_mode from manypens.draw.mcp_tabs)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def find(tabs: list[Tab], tab_id: str | None) -> Tab:
    """The tab `tab_id` of the list, the first one for None; TabError not_found otherwise."""
    if tab_id is None:
        return tabs[0]
    for tab in tabs:
        if tab.id == tab_id:
            return tab
    raise TabError("not_found", f"Tab {tab_id} not found")


def checked_name(name: object) -> str:
    """A tab name as given, without white space at its ends; TabError invalid_name if it is empty
    or too long."""
    cleaned = trimmed(name) if isinstance(name, str) else ""
    if not valid_name(cleaned):
        raise TabError(
            "invalid_name", f"A tab name has 1 to {name_max()} characters, not only spaces."
        )
    return cleaned


def _root(doc: Doc) -> Map:
    if ROOT not in doc:
        doc[ROOT] = Map()
    return doc.get(ROOT, type=Map)


def _write(root: Map, tab: Tab) -> None:
    root[tab.id] = Map({"name": tab.name, "order": tab.order})


def create(doc: Doc, name: str, tab_id: str | None = None, language: str | None = None) -> Tab:
    """A new tab after the last one; the implicit first tab gets its entry first, named in the
    language of whoever creates the tab. In a transaction of the caller."""
    tabs = localized(of(doc), language)
    if len(tabs) >= max_tabs():
        raise TabError("too_many_tabs", f"A board has at most {max_tabs()} tabs.")
    root = _root(doc)
    if not len(root):
        for implicit in tabs:
            _write(root, implicit)
    tab = Tab(tab_id or str(uuid.uuid4()), checked_name(name), math.floor(tabs[-1].order) + 1)
    _write(root, tab)
    return tab


def rename(doc: Doc, tab_id: str, name: str) -> Tab:
    tabs = of(doc)
    old = find(tabs, tab_id)
    tab = Tab(old.id, checked_name(name), old.order)
    root = _root(doc)
    if old.id in root:
        root[old.id]["name"] = tab.name
    else:  # the implicit first tab
        _write(root, tab)
    return tab


def delete(doc: Doc, tab_id: str) -> tuple[Tab, list[str]]:
    """Delete the tab and every element on it; the last tab cannot be deleted. Returns the tab and
    the IDs of the deleted elements."""
    tabs = of(doc)
    tab = find(tabs, tab_id)
    if len(tabs) == 1:
        raise TabError("last_tab", "The last tab of a board cannot be deleted.")
    elements = doc.get("elements", type=Map) if "elements" in doc else None
    gone: list[str] = []
    if elements is not None:
        on_tab = split(elements.to_py(), tabs)[tab.id]
        gone = list(on_tab)
        for eid in gone:
            del elements[eid]
    del _root(doc)[tab.id]
    return tab, gone


__all__ = [
    "FIELDS",
    "FIRST_NAME",
    "FIRST_NAMES",
    "MAIN",
    "ROOT",
    "Tab",
    "TabError",
    "checked_name",
    "create",
    "delete",
    "entry_error",
    "find",
    "first_name",
    "from_raw",
    "localized",
    "max_tabs",
    "name_max",
    "of",
    "raw_tabs",
    "rename",
    "split",
    "tab_of",
    "valid_id",
    "valid_name",
]
