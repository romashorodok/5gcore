#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
BUILD_ROOT=${BUILD_ROOT:-"$ROOT/.build/baresip-macos"}
PREFIX=${PREFIX:-"$BUILD_ROOT/prefix"}

if [ ! -x "$PREFIX/bin/baresip" ]; then
    "$ROOT/scripts/build-baresip-macos.sh"
fi

mkdir -p "$BUILD_ROOT/config"
sed "s|PREFIX|$PREFIX|g" \
    "$ROOT/config/baresip/macos/config" > "$BUILD_ROOT/config/config"
cp "$ROOT/config/baresip/macos/accounts" "$BUILD_ROOT/config/accounts"

export DYLD_LIBRARY_PATH="$PREFIX/lib${DYLD_LIBRARY_PATH:+:$DYLD_LIBRARY_PATH}"
exec "$PREFIX/bin/baresip" -f "$BUILD_ROOT/config"
