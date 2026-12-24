#!/usr/bin/env bash
# Download the packages of Ubuntu that the browsers of Playwright need, so that a slow mirror does
# not use up the time of a job:
#
#   scripts/apt-browser-packages.sh BROWSER [BROWSER ...]
#
# It runs after scripts/apt-update.sh and before `playwright install --with-deps`, which installs
# the packages with apt-get and has no time limit of its own: a mirror that is slow but does not
# fail (60 kB/s for 55 MB) took a quarter of an hour there. This script only downloads, into the
# cache of apt, from which that installation then takes the packages. Every attempt has a time
# limit. After the first one that does not succeed, the runner's next mirror comes first
# (scripts/apt-next-mirror.sh); every further attempt is a new connection and keeps what is there, a
# half-loaded package included. Stopping apt-get is safe, as nothing is installed
# yet.
#
# Packages that are still missing after the last attempt are left to the installation, which
# downloads them itself, or fails and says why. The script itself fails when Playwright does not
# say which packages it needs.
set -euo pipefail

# Seconds per attempt. Normally the download takes a few seconds; the first limit is short, so
# that a slow mirror is left soon.
LIMITS=(60 120 120)

if [ "$#" -eq 0 ]; then
    echo "usage: scripts/apt-browser-packages.sh BROWSER [BROWSER ...]" >&2
    exit 2
fi
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
sudo=()
if [ "$(id -u)" -ne 0 ]; then
    sudo=(sudo)
fi

# Playwright lists what apt-get would install or upgrade, one package per line, indented by two
# spaces, and ends with exit code 1 when there is any.
listed="$(uv run --no-sync playwright install-deps --dry-run "$@" 2>&1)" || true
if grep -q "All system dependencies are installed" <<<"$listed"; then
    echo "apt-browser-packages: every package is installed"
    exit 0
fi
packages=()
if grep -q "^Missing system dependencies" <<<"$listed"; then
    mapfile -t packages < <(sed -nE 's/^  ([a-z0-9][a-z0-9+.:-]*)$/\1/p' <<<"$listed")
fi
if [ "${#packages[@]}" -eq 0 ]; then
    echo "$listed"
    echo "::error::apt-browser-packages: playwright install-deps --dry-run lists no packages" \
        "(see the lines above)"
    exit 1
fi

for index in "${!LIMITS[@]}"; do
    limit="${LIMITS[$index]}"
    attempt="attempt $((index + 1)) of ${#LIMITS[@]}"
    echo "apt-browser-packages: downloading ${#packages[@]} packages ($attempt, up to $limit s)"
    code=0
    "${sudo[@]}" timeout --kill-after=10 "$limit" \
        apt-get install -y --no-install-recommends --download-only "${packages[@]}" || code=$?
    if [ "$code" -eq 0 ]; then
        echo "apt-browser-packages: the packages are downloaded"
        exit 0
    fi
    # timeout ends with 124 when the time is up, with 137 when it had to kill apt-get
    case "$code" in
        124 | 137) echo "apt-browser-packages: $attempt stopped after $limit s" ;;
        *) echo "apt-browser-packages: $attempt failed (exit code $code)" ;;
    esac
    "$here/apt-next-mirror.sh"
done
echo "::warning::apt-browser-packages: the packages of the browsers are not all downloaded after" \
    "${#LIMITS[@]} attempts; the installation downloads the rest"
