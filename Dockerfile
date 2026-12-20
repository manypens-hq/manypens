# The container image of ManyPens: the server with its web interface, SQLite or PostgreSQL, the
# data in the volume /data. docs/installation.md#docker describes how to run it.
#
#   docker build -t manypens .
#
# builds the wheels of every package of this checkout (packages/*: the web interface with Node.js,
# in a stage of its own) and installs them: the suite manypens with all its packages. The workflow
# Packages (.github/workflows/packages.yml) installs the wheels it has built and checked instead,
# so that the image holds exactly those files:
#
#   docker buildx build --build-arg WHEEL_SOURCE=dist --build-context dist=DIR .
#
# where DIR holds those wheels and their SHA256SUMS, and nothing else.
#
# The stages:
#   wheel-tree   the wheels built from the sources (uv build --all-packages --wheel, as the
#                installation test and the workflows build them); the only stage with Node.js
#   wheel-dist   the wheels from the build context "dist", checked: only wheels and SHA256SUMS,
#                each wheel listed there and of the SHA-256 it lists
#   requirements the dependencies of the server with their hashes, from uv.lock
#   venv         a virtual environment with the dependencies (each file checked against its hash,
#                only wheels: nothing is compiled) and the wheels; pip check
#   runtime      the image: Python and the virtual environment, without Node.js, uv, or a
#                compiler; runs as the user manypens (UID and GID 10001)
#
# Every base image is pinned by its digest, the digest of its index of platforms (linux/amd64 and
# linux/arm64 among them); the tag in front of it names the version and is only read by people.
# The stages that do not depend on the platform run on the platform of the build.

ARG PYTHON_IMAGE=python:3.13.18-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
ARG NODE_IMAGE=node:24.23.0-trixie-slim@sha256:83079001d4ca6bf276035aa1c7b819b9542fc87a858a4fdc52ccc014bbf92143
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.11.32@sha256:df4cae8f3a96d175e2e5f992e597550000edbe78fdc2594d5cd8de1a217f504c
# Where the wheels come from: "tree" (built here) or "dist" (the build context of that name)
ARG WHEEL_SOURCE=tree

FROM --platform=$BUILDPLATFORM ${UV_IMAGE} AS uv
FROM --platform=$BUILDPLATFORM ${NODE_IMAGE} AS node

FROM --platform=$BUILDPLATFORM ${PYTHON_IMAGE} AS wheel-tree
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && node --version && npm --version
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /src
COPY . .
# The Python of this image, never one that uv downloads
ENV UV_PYTHON_DOWNLOADS=never
RUN uv build --all-packages --wheel --out-dir /wheel

FROM --platform=$BUILDPLATFORM ${PYTHON_IMAGE} AS wheel-dist
COPY --from=dist / /wheel/
RUN set -eu; \
    cd /wheel; \
    [ -f SHA256SUMS ] || { echo "The build context dist has no SHA256SUMS" >&2; exit 1; }; \
    for file in $(ls -A); do \
        case "$file" in \
            SHA256SUMS) ;; \
            *.whl) grep -q "  $file\$" SHA256SUMS \
                || { echo "The wheel $file is not in SHA256SUMS" >&2; exit 1; } ;; \
            *) echo "The build context dist has to hold only wheels and SHA256SUMS, it holds $file" >&2; exit 1 ;; \
        esac; \
    done; \
    sha256sum --check --strict --ignore-missing SHA256SUMS; \
    rm SHA256SUMS

FROM wheel-${WHEEL_SOURCE} AS wheel

FROM --platform=$BUILDPLATFORM ${UV_IMAGE} AS requirements
WORKDIR /lock
# The workspace as uv.lock describes it: the pyproject.toml at the top and the one of each package
COPY pyproject.toml uv.lock ./
COPY packages/core/pyproject.toml packages/core/
COPY packages/draw/pyproject.toml packages/draw/
COPY packages/projects/pyproject.toml packages/projects/
COPY packages/suite/pyproject.toml packages/suite/
# The dependencies of the server and of PostgreSQL, as locked, with the hashes of their files;
# not the development tools, not the packages of the workspace (their wheels are installed on
# their own)
RUN ["/uv", "export", "--frozen", "--no-dev", "--extra", "postgres", "--no-emit-workspace", \
     "--format", "requirements.txt", "--output-file", "/requirements.txt"]

FROM ${PYTHON_IMAGE} AS venv
COPY --from=requirements /requirements.txt /tmp/requirements.txt
COPY --from=wheel /wheel/ /tmp/wheel/
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
RUN python -m venv /opt/manypens \
    && /opt/manypens/bin/pip install --require-hashes --only-binary :all: -r /tmp/requirements.txt \
    && /opt/manypens/bin/pip install --no-deps /tmp/wheel/*.whl \
    && /opt/manypens/bin/pip check

FROM ${PYTHON_IMAGE} AS runtime
ARG VERSION=
ARG REVISION=
LABEL org.opencontainers.image.title="ManyPens" \
      org.opencontainers.image.description="A self-hosted platform on which people and agents work together: a whiteboard, missions and tasks, and an MCP server." \
      org.opencontainers.image.source="https://github.com/manypens-hq/manypens" \
      org.opencontainers.image.url="https://github.com/manypens-hq/manypens" \
      org.opencontainers.image.documentation="https://github.com/manypens-hq/manypens/blob/main/docs/installation.md#docker" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"
# A user of its own with a fixed UID, so that the owner of the files in /data stays the same from
# one image to the next. The directory is for that user only, as `manypens init` would create it;
# a new named volume takes over its owner and mode.
RUN groupadd --system --gid 10001 manypens \
    && useradd --system --uid 10001 --gid manypens --home-dir /data --no-create-home \
        --shell /usr/sbin/nologin manypens \
    && install -d -m 0700 -o manypens -g manypens /data
COPY --from=venv /opt/manypens /opt/manypens
COPY docker/entrypoint.sh /usr/local/bin/manypens-entrypoint
ENV PATH=/opt/manypens/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    MP_DATA_DIR=/data \
    MP_HOST=0.0.0.0
VOLUME /data
EXPOSE 8100
USER 10001:10001
WORKDIR /data
# /api/health answers 200 when the server runs and reaches its database. Python asks, since the
# image has no curl; the port is the one of MP_PORT, or the default. While the server starts, it is
# asked every 2 seconds, then every 30.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --start-interval=2s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/health' % (os.environ.get('MP_PORT') or '8100'), timeout=4)"]
ENTRYPOINT ["manypens-entrypoint"]
