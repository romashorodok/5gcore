#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
MACHINE="${PODMAN_MACHINE:-podman-machine-default}"
REMOTE_ROOT="${PYVNET_REMOTE_ROOT:-$ROOT}"

exec podman machine ssh "$MACHINE" \
    "cd '$REMOTE_ROOT' && python3 examples/core_ims_pyvnet_bridge.py --mode scan"
