#!/bin/sh
set -eu

MONGO_URI=${MONGO_URI:-mongodb://admin:admin@127.0.0.1:27017/kamailio?authSource=admin}
IMPI=${IMPI:-999700000000001}

if ! command -v mongosh >/dev/null 2>&1; then
    echo "mongosh is required on the host" >&2
    exit 1
fi

mongosh "$MONGO_URI" --quiet \
    --eval "db.ims_subscribers.deleteOne({impi: '$IMPI'})"
