"""ManyPens: a self-hosted platform on which people and agents work together."""

from importlib.metadata import version
from pkgutil import extend_path

# The platform (manypens-core) and every tool of it (manypens-draw, ...) are packages of their own
# that share the package manypens: the tool brings manypens/<tool>/ and no manypens/__init__.py.
# Installed into one environment they share one directory, and this changes nothing there; installed
# editable (a checkout with `uv sync`) each one is in a directory of its own (packages/<name>/src),
# and extend_path makes manypens.draw found in its directory too.
__path__ = extend_path(__path__, __name__)

__version__ = version("manypens-core")  # from the package metadata (packages/core/pyproject.toml)
