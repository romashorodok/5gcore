#!/bin/sh
set -eu

for _ in $(seq 1 60); do
    IMS_IP=$(ip -4 -o address show dev uesimtun1 2>/dev/null | awk '{split($4, a, "/"); print a[1]}')
    [ -n "${IMS_IP:-}" ] && break
    sleep 1
done

if [ -z "${IMS_IP:-}" ]; then
    echo "uesimtun1 did not receive an IMS address" >&2
    exit 1
fi

ip route replace 10.33.0.0/24 dev uesimtun1

exec /usr/local/bin/rtpengine \
    --foreground \
    --interface=host/eth0!127.0.0.1 \
    --interface=ims/"$IMS_IP" \
    --listen-ng=127.0.0.1:2224 \
    --listen-cli=127.0.0.1:9902 \
    --port-min=40000 \
    --port-max=40099 \
    --tos=184 \
    --log-level=6
