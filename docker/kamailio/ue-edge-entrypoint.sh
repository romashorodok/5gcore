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

HOST_IP=$(getent ahostsv4 host.containers.internal | awk 'NR == 1 {print $1}')
if [ -z "${HOST_IP:-}" ]; then
    echo "host.containers.internal is not resolvable" >&2
    exit 1
fi

sed \
    -e "s/IMS_IP/$IMS_IP/g" \
    -e "s/HOST_IP/$HOST_IP/g" \
    /etc/kamailio/ue-edge.cfg.template > /tmp/ue-edge.cfg

exec /usr/local/sbin/kamailio -DD -E -f /tmp/ue-edge.cfg
