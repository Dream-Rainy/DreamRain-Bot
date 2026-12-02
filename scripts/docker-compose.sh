#!/bin/sh
set -eu

DREAMRAIN_HOST_UID="$(id -u)"
DREAMRAIN_HOST_GID="$(id -g)"
export DREAMRAIN_HOST_UID DREAMRAIN_HOST_GID

exec docker compose "$@"
