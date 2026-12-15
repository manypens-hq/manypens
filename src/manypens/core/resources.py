"""Files that come with the application: the built web interface.

It is part of the package (manypens/static) and is found through importlib.resources, wherever the package is
installed. In a checkout (development and tests, with the package in src/) the web interface is built into the
package as well (web/scripts/build.mjs; ignored by git); so is the bundle of the interface of Draw
(manypens/draw/static, found through manypens.draw.tool).

The files of the whiteboard (the schema of the board format and the fonts) are found by manypens.draw.resources with
the helpers here.
"""

from importlib.resources import files
from pathlib import Path


def package_dir() -> Path:
    """The directory of the package manypens."""
    root = files("manypens")
    if not isinstance(root, Path):  # e.g. imported from a zip archive: the server needs real files
        raise RuntimeError(f"ManyPens has to be installed as files, not in {root}")
    return root


def _checkout() -> Path | None:
    """The top of the checkout if the package is the one in its src/ directory (not installed)."""
    src = package_dir().parent
    if src.name == "src" and (src.parent / "pyproject.toml").is_file():
        return src.parent
    return None


def find_resource(in_package: str, in_checkout: str) -> Path:
    """A file or directory that ships with the package: `in_package` below the package directory, or, in a checkout
    that has not built it into the package, `in_checkout` below the top of the checkout."""
    path = package_dir() / in_package
    if path.exists():
        return path
    checkout = _checkout()
    if checkout is not None and (checkout / in_checkout).exists():
        return checkout / in_checkout
    raise RuntimeError(f"ManyPens is incomplete: {in_package} is missing in the package ({package_dir()})")


def static_dir() -> Path:
    """The built web interface (index.html, assets/). It may be missing in a checkout before the first build."""
    return package_dir() / "static"
