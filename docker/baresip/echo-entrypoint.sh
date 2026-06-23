#!/bin/sh
set -eu

for _ in $(seq 1 60); do
    IMS_IF=$(ip -4 -o address show | awk '$4 ~ /^10\.46\./ {print $2; exit}')
    IMS_IP=$(ip -4 -o address show dev "${IMS_IF:-}" 2>/dev/null | awk '{split($4, a, "/"); print a[1]}')
    [ -n "${IMS_IP:-}" ] && break
    sleep 1
done

if [ -z "${IMS_IP:-}" ]; then
    echo "No UE tunnel received an IMS address" >&2
    exit 1
fi

ip route replace 10.33.0.0/24 dev "$IMS_IF"

sed \
    -e "s/IMS_IP/$IMS_IP/g" \
    -e "s/IMS_IF/$IMS_IF/g" \
    /etc/baresip/config.template > /tmp/config
cp /etc/baresip/accounts /tmp/accounts

exec /usr/local/bin/baresip -f /tmp
