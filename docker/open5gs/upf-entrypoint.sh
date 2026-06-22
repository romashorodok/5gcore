#!/bin/sh
set -eu

if [ ! -c /dev/net/tun ]; then
    echo "UPF requires /dev/net/tun; expose it with devices: /dev/net/tun:/dev/net/tun" >&2
    exit 69
fi

if ! ip link show dev ogstun >/dev/null 2>&1; then
    ip tuntap add name ogstun mode tun
fi

ip link set ogstun up
ip address replace 10.45.0.1/16 dev ogstun
ip address replace 10.46.0.1/16 dev ogstun
ip -6 address replace 2001:db8:cafe::1/48 dev ogstun

if ! ip route show 10.45.0.0/16 dev ogstun | grep -q .; then
    ip route replace 10.45.0.0/16 dev ogstun
fi

if ! ip route show 10.46.0.0/16 dev ogstun | grep -q .; then
    ip route replace 10.46.0.0/16 dev ogstun
fi

if ! ip -6 route show 2001:db8:cafe::/48 dev ogstun | grep -q .; then
    ip -6 route replace 2001:db8:cafe::/48 dev ogstun
fi

if ! iptables -t nat -C POSTROUTING -s 10.46.0.0/16 -j MASQUERADE 2>/dev/null; then
    iptables -t nat -A POSTROUTING -s 10.46.0.0/16 -j MASQUERADE
fi

if ! iptables -t nat -C POSTROUTING -s 10.45.0.0/16 -j MASQUERADE 2>/dev/null; then
    iptables -t nat -A POSTROUTING -s 10.45.0.0/16 -j MASQUERADE
fi

exec /usr/local/bin/open5gs-entrypoint upf "$@"
