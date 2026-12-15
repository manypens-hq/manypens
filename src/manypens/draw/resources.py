"""Files of the whiteboard that come with the application: the schema of the board format and the fonts.

They are part of the package (manypens/draw/schema, manypens/draw/fonts) and are found through importlib.resources,
wherever the package is installed (manypens.core.resources).

In a checkout (development and tests, with the package in src/) they are kept at the top of the checkout (schema/,
assets/fonts/) and copied into the package only when the wheel is built (pyproject.toml), so there they are taken
from the checkout. That fallback applies only to a package in src/ next to pyproject.toml, never to an installed
one.
"""

from pathlib import Path

from manypens.core.resources import find_resource

SCHEMA_FILE = "manypens-board-v1.json"
FONT_FILE = "Kalam-Regular.ttf"


def schema_file() -> Path:
    """The JSON schema of the board format."""
    return find_resource(f"draw/schema/{SCHEMA_FILE}", f"schema/{SCHEMA_FILE}")


def fonts_dir() -> Path:
    """The fonts for measuring and rendering text: Kalam, and fallback fonts in fallback/."""
    path = find_resource("draw/fonts", "assets/fonts")
    if not (path / FONT_FILE).is_file():
        raise RuntimeError(f"ManyPens is incomplete: fonts/{FONT_FILE} is missing in {path}")
    return path
