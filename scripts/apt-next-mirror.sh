#!/usr/bin/env bash
# Let apt on a runner of Ubuntu load from the next mirror of Ubuntu, after the first one was slow
# or failed:
#
#   scripts/apt-next-mirror.sh
#
# The runners of GitHub name their mirrors in /etc/apt/apt-mirrors.txt, one per line with a
# priority: first one close to the runner, then archive.ubuntu.com and security.ubuntu.com. apt
# goes on to the next one only when a download fails, not when it is slow. This script gives the
# first mirror the last priority, so it stays there in case the others fail. The package sources
# and their signing keys stay as they are, and so apt checks every list and package as before.
#
# Without that file, or when the first mirror was moved already, it changes nothing: trying again
# still helps then, as a new connection is often fast where the last one was slow.
set -euo pipefail

# MP_APT_MIRRORS names another file (the tests of the script use one of their own)
mirrors="${MP_APT_MIRRORS:-/etc/apt/apt-mirrors.txt}"
first='[[:space:]]priority:1[[:space:]]*$'

if ! grep -Eqs "$first" "$mirrors"; then
    echo "apt-next-mirror: no other mirror to move to, trying again with the same ones"
    exit 0
fi
sudo=()
if [ "$(id -u)" -ne 0 ]; then
    sudo=(sudo)
fi
"${sudo[@]}" sed -i -E "s/$first/\tpriority:9/" "$mirrors"
echo "apt-next-mirror: the first mirror is the last one now:"
sed 's/^/  /' "$mirrors"
