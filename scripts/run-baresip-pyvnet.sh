#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
BUILD_ROOT=${BUILD_ROOT:-"$ROOT/.build/baresip-macos"}
PREFIX=${PREFIX:-"$BUILD_ROOT/prefix"}
PORT_FILE="$ROOT/pyvnet-bridge/ports.env"

if [ ! -f "$PORT_FILE" ]; then
    echo "Missing $PORT_FILE" >&2
    echo "Start the pyvnet bridge first: make pyvnet-bridge" >&2
    exit 1
fi

# shellcheck disable=SC1090
. "$PORT_FILE"

if [ ! -x "$PREFIX/bin/baresip" ]; then
    "$ROOT/scripts/build-baresip-macos.sh"
fi

mkdir -p "$BUILD_ROOT/pyvnet-config"
sed "s|PREFIX|$PREFIX|g" \
    "$ROOT/config/baresip/pyvnet/config" > "$BUILD_ROOT/pyvnet-config/config"
sed \
    -e "s|PYVNET_SIP_HOST|$PYVNET_SIP_HOST|g" \
    -e "s|PYVNET_SIP_PORT|$PYVNET_SIP_PORT|g" \
    "$ROOT/config/baresip/pyvnet/accounts" > "$BUILD_ROOT/pyvnet-config/accounts"

export DYLD_LIBRARY_PATH="$PREFIX/lib${DYLD_LIBRARY_PATH:+:$DYLD_LIBRARY_PATH}"
exec "$PREFIX/bin/baresip" -f "$BUILD_ROOT/pyvnet-config"
