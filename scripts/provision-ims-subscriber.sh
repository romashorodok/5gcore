#!/bin/sh
set -eu

MONGO_URI=${MONGO_URI:-mongodb://admin:admin@127.0.0.1:27017/admin?authSource=admin}

if ! command -v mongosh >/dev/null 2>&1; then
    echo "mongosh is required on the host, or run: podman compose exec mongodb mongosh ..." >&2
    exit 1
fi

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

mongosh "$MONGO_URI" --quiet "$SCRIPT_DIR/../config/kamailio/init.js"
