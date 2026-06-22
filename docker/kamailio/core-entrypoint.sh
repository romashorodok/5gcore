#!/bin/sh
set -eu

ip route replace 10.46.0.0/16 via 10.33.0.50

exec /usr/local/sbin/kamailio -DD -E "$@"
