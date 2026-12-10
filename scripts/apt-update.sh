#!/usr/bin/env bash
# Load the package lists of apt on a runner of Ubuntu, and make sure that those of Ubuntu itself
# are among them, before anything is installed with apt-get:
#
#   scripts/apt-update.sh [PACKAGE ...]
#
# On the runners of GitHub, `apt-get update` now and then loads only the other package sources of
# the image (Microsoft's) and not those of Ubuntu, and still ends with exit code 0; the installation
# after it then fails with "Unable to locate package" or "has no installation candidate". This
# script runs `apt-get update` up to three times, with a pause in between, until the lists of
# Ubuntu are loaded: the components main and universe of the release itself (not only of its
# security or updates suites) are among the sources apt knows, and every PACKAGE has a candidate
# for installation. Otherwise it ends with exit code 1 and says which part
# is missing.
#
# It also tells apt to retry a failed download (Acquire::Retries), in a file of the configuration of
# apt, so that later calls of apt-get, such as the one of `playwright install --with-deps`, retry
# as well. Those keep the lists loaded here when a source fails to load again.
set -euo pipefail

ATTEMPTS=3
PAUSE=10
RETRIES=3
# The output of apt-cache is read below; in another language its words would differ
export LC_ALL=C
# The release of the runner (for example resolute), the name of its base suite. MP_OS_RELEASE
# names another file to read it from (the tests of the script use one of their own).
os_release="${MP_OS_RELEASE:-/etc/os-release}"
codename="$(. "$os_release" && echo "${VERSION_CODENAME:-}")"
if [ -z "$codename" ]; then
    echo "::error::apt-update: no VERSION_CODENAME in $os_release"
    exit 1
fi

# Root on a runner is reached with sudo; in a container that runs as root there may be none.
sudo=()
if [ "$(id -u)" -ne 0 ]; then
    sudo=(sudo)
fi

# The directory of the configuration files of apt (normally /etc/apt/apt.conf.d/), as apt reads it
parts=""
eval "$(apt-config shell parts Dir::Etc::parts/d)"
if [ -z "$parts" ]; then
    echo "::error::apt-update: apt-config names no directory for the configuration of apt"
    exit 1
fi
echo "Acquire::Retries \"$RETRIES\";" | "${sudo[@]}" tee "${parts%/}/80-retries" >/dev/null

# What is missing after a load, one line each; nothing when the lists of Ubuntu are complete
missing() {
    local sources component package candidate
    sources="$(apt-cache policy)"
    for component in main universe; do
        # A line "release v=...,o=Ubuntu,a=<codename>,...,c=<component>,b=..." per loaded list
        if ! grep -E "[ ,]o=Ubuntu(,|$)" <<<"$sources" | grep -E "[ ,]a=$codename(,|$)" |
            grep -Eq "[ ,]c=$component(,|$)"; then
            echo "the component $component of Ubuntu $codename is not among the package sources"
        fi
    done
    for package in "$@"; do
        candidate="$(apt-cache policy "$package" | sed -n 's/^ *Candidate: //p')"
        if [ -z "$candidate" ] || [ "$candidate" = "(none)" ]; then
            echo "the package $package has no installation candidate"
        fi
    done
}

for attempt in $(seq "$ATTEMPTS"); do
    echo "apt-update: loading the package lists (attempt $attempt of $ATTEMPTS)"
    # The exit code of apt-get update says little here: it is 0 when a source failed to load.
    # What counts is the check after it.
    "${sudo[@]}" apt-get update -o Acquire::Retries="$RETRIES" || true
    gaps="$(missing "$@")"
    if [ -z "$gaps" ]; then
        echo "apt-update: the package lists of Ubuntu are loaded"
        exit 0
    fi
    echo "apt-update: after attempt $attempt of $ATTEMPTS:"
    sed 's/^/  /' <<<"$gaps"
    if [ "$attempt" -lt "$ATTEMPTS" ]; then
        sleep "$PAUSE"
    fi
done
echo "::error::apt-get update did not load the package lists of Ubuntu in $ATTEMPTS attempts" \
    "(see the lines above); the runner cannot install packages with apt, try the run again"
exit 1
