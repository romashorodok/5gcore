#!/bin/sh
set -eu

service="${1:-}"

case "$service" in
    nrf|scp|amf|smf|upf|ausf|udm|udr|pcf|nssf|bsf)
        ;;
    *)
        echo "Unsupported Open5GS service: ${service:-<empty>}" >&2
        exit 64
        ;;
esac

shift
binary="/opt/open5gs/bin/open5gs-${service}d"
config="/etc/open5gs/${service}.yaml"

if [ ! -x "$binary" ]; then
    echo "Open5GS daemon is missing or not executable: $binary" >&2
    exit 66
fi

if [ ! -r "$config" ]; then
    echo "Open5GS configuration is missing or unreadable: $config" >&2
    exit 66
fi

exec "$binary" -c "$config" "$@"

