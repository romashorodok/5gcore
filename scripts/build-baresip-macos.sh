#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
BUILD_ROOT=${BUILD_ROOT:-"$ROOT/.build/baresip-macos"}
PREFIX=${PREFIX:-"$BUILD_ROOT/prefix"}
LIBRE_SOURCE="$BUILD_ROOT/libre"

mkdir -p "$BUILD_ROOT"

if [ ! -d "$LIBRE_SOURCE/.git" ]; then
    git clone --depth 1 --branch v4.9.0 \
        https://github.com/baresip/re.git "$LIBRE_SOURCE"
fi

cmake -S "$LIBRE_SOURCE" -B "$BUILD_ROOT/libre-build" \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX="$PREFIX"
cmake --build "$BUILD_ROOT/libre-build" --parallel
cmake --install "$BUILD_ROOT/libre-build"

PKG_CONFIG_PATH="$PREFIX/lib/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}" \
cmake -S "$ROOT/third_party/baresip" -B "$BUILD_ROOT/baresip-build" \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX="$PREFIX" \
    -DMODULES="account;auconv;auresamp;contact;coreaudio;g711;menu;netroam;stdio;uuid"
cmake --build "$BUILD_ROOT/baresip-build" --parallel
cmake --install "$BUILD_ROOT/baresip-build"

mkdir -p "$BUILD_ROOT/config"
sed "s|PREFIX|$PREFIX|g" \
    "$ROOT/config/baresip/macos/config" > "$BUILD_ROOT/config/config"
cp "$ROOT/config/baresip/macos/accounts" "$BUILD_ROOT/config/accounts"

printf 'Baresip installed at %s\n' "$PREFIX/bin/baresip"
printf 'Configuration installed at %s\n' "$BUILD_ROOT/config"
