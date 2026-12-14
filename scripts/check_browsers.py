#!/usr/bin/env python3
"""Check that the Playwright browsers of the installed Playwright version are there.

    uv run python scripts/check_browsers.py chromium [firefox]

Every Playwright version needs browsers of its own revision. After an update of
Playwright in uv.lock, or where other revisions are installed (for example in
PLAYWRIGHT_BROWSERS_PATH), every browser test would fail on its own with the
same error. scripts/test.sh runs this check first in the sections that open a
browser: it launches each named browser once, headless as the tests do, and
on a failure names the command that installs the missing browsers.

Exit code 0 if every browser launched, 1 if one did not, 2 for wrong usage.
"""

import argparse
import sys
from importlib.metadata import version

from playwright.sync_api import Error, sync_playwright

BROWSERS = ("chromium", "firefox")


def failures(names: list[str]) -> dict[str, str]:
    """The browsers that do not launch, each with the first line of its error."""
    found: dict[str, str] = {}
    with sync_playwright() as playwright:
        for name in names:
            try:
                getattr(playwright, name).launch().close()
            except Error as exc:
                lines = str(exc).strip().splitlines()
                found[name] = lines[0] if lines else type(exc).__name__
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="check_browsers.py", description=__doc__.split("\n\n")[0] if __doc__ else None
    )
    parser.add_argument("browsers", nargs="+", choices=BROWSERS, metavar="BROWSER")
    names = list(dict.fromkeys(parser.parse_args(argv).browsers))
    failed = failures(names)
    if not failed:
        print(f"Playwright {version('playwright')}: {', '.join(names)} launch")
        return 0
    for name, error in failed.items():
        print(f"check_browsers.py: {name} does not launch: {error}", file=sys.stderr)
    print(
        f"check_browsers.py: install the browsers of Playwright {version('playwright')} with: "
        f"uv run playwright install {' '.join(failed)}",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
