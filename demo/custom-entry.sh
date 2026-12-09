#!/bin/sh
# The reused CoreX example reports its real network namespace in its self-check.
export COREX_CLIENT_NETNS="$(readlink /proc/self/ns/net)"
exec /app/program "$@"
