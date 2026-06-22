#!/bin/sh
set -eu

ip route replace 10.46.0.0/16 via 10.33.0.50

exec /usr/local/bin/rtpengine \
    --foreground \
    --interface=core/10.33.0.124 \
    --listen-ng=10.33.0.124:2223 \
    --listen-cli=10.33.0.124:9901 \
    --port-min=49000 \
    --port-max=49999 \
    --tos=184 \
    --log-level=6
