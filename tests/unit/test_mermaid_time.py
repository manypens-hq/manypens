"""Reading a Mermaid text takes time in proportion to its length, also for the texts that are
hardest for the reader: a part that is never closed (data @{, a markdown string, an accessible
description) joins every line after it, and a label far too long is refused before any pattern
reads it. Each of these texts at the largest size (MAX_SOURCE) is read or refused within a second;
a reader whose time grows with the square of the length needs minutes for them."""

from __future__ import annotations

import time

import pytest

from manypens.draw.mermaid import MAX_SOURCE, MermaidError, parse

# Far above what these texts take (well under 0.1 s), far below what the square of their length takes
SECONDS = 1.0

HEAD = "flowchart TD\n"
HARD = {
    "data never closed": HEAD + "A@{ label: x\n" + "\n" * 99_000,
    "data with a quote never closed": HEAD + 'A@{ label: "x\n' + "\n" * 99_000,
    "data reopened on every line": HEAD + "A@{ label: x\n" + "B@{\n" * 24_000,
    "markdown string never closed": HEAD + 'A["`x\n' + "y\n" * 49_000,
    "description never closed": HEAD + "accDescr {\n" + "x\n" * 49_000,
    "emphasis that never closes": HEAD + 'A["`' + "*a " * 30_000 + '`"]',
    "edge label of emphasis": HEAD + "A -->|" + "_a " * 30_000 + "| B",
}


@pytest.mark.parametrize("name", list(HARD))
def test_texts_that_are_hard_to_read_take_little_time(name: str) -> None:
    text = HARD[name]
    assert len(text) <= MAX_SOURCE
    start = time.perf_counter()
    with pytest.raises(MermaidError):
        parse(text)
    assert time.perf_counter() - start < SECONDS
