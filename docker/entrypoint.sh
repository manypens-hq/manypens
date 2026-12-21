#!/bin/sh
# The start of the container image of ManyPens (Dockerfile).
#
#   no arguments           `manypens init`, then `manypens serve`
#   serve ..., migrate ... `manypens init`, then `manypens serve ...` or `manypens migrate ...`
#   init ..., search ...   `manypens init ...`, `manypens search rebuild ...`
#   -...                   `manypens --version`, ...: options of `manypens`
#   anything else          runs as given, for example `sh` or `sh -c id`
#
# `manypens init` creates the data directory /data with manypens.toml and a generated secret on the
# first start, or keeps an existing manypens.toml; either way it migrates the database. It runs
# before `serve` and `migrate`, since both need the secret of manypens.toml, which a new volume does
# not have yet. Before `serve` it tells init that the server follows, so that init does not ask to
# start one (manypens.cli). `search` needs the secret as well, but a volume without one has no
# index to rebuild: it runs as it is and says so. `exec` puts `manypens` in the place of this
# shell, so that the stop signal of `docker stop` reaches the server directly; it ends within 8
# seconds, inside the 10 that Docker waits (docs/operations.md).
#
# The settings come from the MP_* environment variables and from manypens.toml in /data, as for
# every installation (docs/configuration.md); the image sets MP_DATA_DIR=/data and MP_HOST=0.0.0.0.
# Change the port with MP_PORT, not with `serve --port`: the health check of the image asks MP_PORT.
set -eu

if [ "$#" -eq 0 ]; then
    set -- serve
fi
case "$1" in
    serve)
        MANYPENS_SERVER_FOLLOWS=1 manypens init
        exec manypens "$@"
        ;;
    migrate)
        manypens init
        exec manypens "$@"
        ;;
    init | search | -*)
        exec manypens "$@"
        ;;
esac
exec "$@"
