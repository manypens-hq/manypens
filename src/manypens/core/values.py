"""The kind of a value given by a caller, in words and without the value itself.

Messages about invalid input are returned to the agent and stored in the action log, which the
owners of the workspace read. A value given in the wrong place may be a secret (a token, a key),
so such a message names what kind of value was given, never the value: its type, and the length
of a text, list, or object."""

from __future__ import annotations


def kind_of(value: object) -> str:
    """What kind of value `value` is, e.g. `a string of 40 characters` or `a number`."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true or false"
    if isinstance(value, (int, float)):
        return "a number"
    if isinstance(value, str):
        return f"a string of {_count(len(value), 'character')}"
    if isinstance(value, (list, tuple)):
        return f"a list of {_count(len(value), 'item')}"
    if isinstance(value, dict):
        return f"an object with {_count(len(value), 'key')}"
    return "a value of another type"


def _count(n: int, word: str) -> str:
    """`n` and the word, in the plural unless n is 1."""
    return f"{n} {word}" if n == 1 else f"{n} {word}s"
