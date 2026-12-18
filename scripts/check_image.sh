#!/usr/bin/env bash
# Start an image of ManyPens and check it, as the workflow Packages does with every image it
# builds (.github/workflows/packages.yml), on linux/amd64 and on linux/arm64:
#
#   scripts/check_image.sh IMAGE VERSION [CONTAINER [PORT]]
#
# The container (default: manypens) starts with an empty volume CONTAINER-data, its port 8100
# published on 127.0.0.1:PORT (default: 8100); on a machine where ManyPens runs already, choose
# another name and port. It has to become healthy (the health check of the image), answer on
# /api/health, say VERSION for `manypens --version`, hold the packages of the suite in VERSION
# (PACKAGES), offer its tools (TOOLS: listed in /api/tools, which lists a tool only when its web
# interface is complete), run as the user of the image (10001), and end with exit code 0 within
# the 10 seconds of `docker stop`. Any other result ends the script
# with exit code 1. The container and its volume are left for a look afterwards.
set -euo pipefail

if [ "$#" -lt 2 ] || [ "$#" -gt 4 ]; then
    echo "usage: scripts/check_image.sh IMAGE VERSION [CONTAINER [PORT]]" >&2
    exit 2
fi
image="$1"
version="$2"
name="${3:-manypens}"
port="${4:-8100}"
# A port is a number from 1 to 65535, written without leading zeros
if ! [[ "$port" =~ ^[1-9][0-9]{0,4}$ ]] || [ "$port" -gt 65535 ]; then
    echo "check_image: not a port: $port" >&2
    exit 2
fi

# The packages the suite manypens installs, and the tools they bring along
PACKAGES="manypens manypens-core manypens-draw manypens-projects"
TOOLS="draw projects"

fail() {
    echo "::error::$1"
    exit 1
}

docker run --detach --name "$name" --volume "$name-data:/data" --publish "127.0.0.1:$port:8100" "$image"
status=starting
for _ in $(seq 60); do
    status="$(docker inspect --format '{{.State.Health.Status}}' "$name")"
    if [ "$status" != "starting" ]; then break; fi
    sleep 2
done
docker logs "$name"
if [ "$status" != "healthy" ]; then
    fail "The container is $status, not healthy"
fi
curl --fail --silent --show-error "http://127.0.0.1:$port/api/health"
echo
if [ "$(docker exec "$name" manypens --version)" != "$version" ]; then
    fail "manypens --version in the image does not say $version"
fi
for package in $PACKAGES; do
    if ! found="$(docker exec "$name" python -c 'import importlib.metadata, sys; print(importlib.metadata.version(sys.argv[1]))' "$package")"; then
        found="none"
    fi
    if [ "$found" != "$version" ]; then
        fail "The image holds $package in the version '$found', not $version"
    fi
done
tools="$(curl --fail --silent --show-error "http://127.0.0.1:$port/api/tools" | jq -r '[.tools[].name] | sort | join(" ")')"
if [ "$tools" != "$TOOLS" ]; then
    fail "The image offers the tools '$tools', not $TOOLS"
fi
if [ "$(docker exec "$name" id -u)" != "10001" ]; then
    fail "The server does not run as the user of the image (10001)"
fi
docker stop --timeout 10 "$name"
code="$(docker inspect --format '{{.State.ExitCode}}' "$name")"
if [ "$code" != "0" ]; then
    fail "The server ended with $code after the stop signal"
fi
echo "check_image: $image is $version with $PACKAGES, offers $TOOLS, is healthy, runs as 10001, and stopped with exit code 0"
