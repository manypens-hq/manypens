"""The rules for the texts people give: names and titles are one line, descriptions and goals may
have several. Both are checked when they are given, with an error code the web interface can name.

A database cannot store every character (PostgreSQL neither NUL nor an unpaired surrogate), and some
characters would show a text differently from what it says: the line and paragraph separators and
the controls that embed, override, or isolate a direction of the text. A line therefore holds no
control character at all; a text of several lines only line breaks and tabs. Line breaks are stored
as LF, whichever form they were sent in."""

from __future__ import annotations

import re
import unicodedata

from fastapi import HTTPException

from manypens.extensions import error

# The line and paragraph separators and the controls of the text direction that reorder the text
# after them (as in the names of the platform).
_LAYOUT_CONTROLS = frozenset("\u2028\u2029\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
_TEXT_CONTROLS_ALLOWED = frozenset("\n\t")


def _has_controls(text: str, allowed: frozenset[str]) -> bool:
    return any(
        (unicodedata.category(c) in ("Cc", "Cs") and c not in allowed) or c in _LAYOUT_CONTROLS
        for c in text
    )


def fits_line(text: str) -> bool:
    """Whether `text` holds only characters a name or a title may hold."""
    return not _has_controls(text, frozenset())


def fits_block(text: str) -> bool:
    """Whether `text` holds only characters a description or a goal may hold."""
    return not _has_controls(text, _TEXT_CONTROLS_ALLOWED)


def line(value: str, limit: int) -> str:
    """A name or a title: without white space around it, 1 to `limit` characters, one line."""
    text = value.strip()
    if not text or len(text) > limit:
        raise error(422, "name_invalid")
    if not fits_line(text):
        raise error(422, "name_control_characters")
    return text


def block(value: str, limit: int, field: str) -> str:
    """A description or a goal: may be empty, at most `limit` characters, several lines. Too long,
    the error names the field and its limit, so that the web interface says which text to shorten
    and by how much."""
    text = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) > limit:
        raise HTTPException(
            status_code=422, detail={"code": "text_too_long", "field": field, "max": limit}
        )
    if not fits_block(text):
        raise error(422, "text_control_characters")
    return text


# The marks of the part of Markdown that the web interface renders (web/projects/markdown.ts), each
# on one line: a fence of code, a heading, a quote, the marker of a list item, a link or an image,
# code, strong, and emphasis (with "_" only around whole words, so snake_case keeps its "_").
_FENCE = re.compile(r"^[ \t]*```[^\n]*$", re.MULTILINE)
_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+", re.MULTILINE)
_QUOTE = re.compile(r"^[ \t]{0,3}>[ \t]?", re.MULTILINE)
_ITEM = re.compile(r"^([ \t]*)(?:[-*+]|\d{1,9}[.)])[ \t]+", re.MULTILINE)
_LINK = re.compile(r"!?\[([^\]\n]+)\]\([^)\s]+\)")
_CODE = re.compile(r"`([^`\n]+)`")
_STRONG = re.compile(r"(\*\*|__)(?=\S)([^\n]*?\S)\1")
_EM_STAR = re.compile(r"(?<![\w*])\*(?=[^\s*])([^\n*]*?[^\s*])\*(?![\w*])")
_EM_UNDERSCORE = re.compile(r"(?<!\w)_(?=[^\s_])([^\n_]*?[^\s_])_(?!\w)")


def plain(markdown: str) -> str:
    """A text in Markdown as it reads, without its marks: for excerpts that show text, not
    Markdown (the search)."""
    text = _FENCE.sub("", markdown)
    text = _HEADING.sub("", text)
    text = _QUOTE.sub("", text)
    text = _ITEM.sub(r"\1", text)
    text = _LINK.sub(r"\1", text)
    text = _CODE.sub(r"\1", text)
    text = _STRONG.sub(r"\2", text)
    text = _EM_STAR.sub(r"\1", text)
    return _EM_UNDERSCORE.sub(r"\1", text)
