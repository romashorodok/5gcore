#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
PIPE="${1:-${PYVNET_PCAP_PIPE:-$ROOT/pyvnet-live.pcap}}"

if [ ! -p "$PIPE" ]; then
    echo "Missing named pipe: $PIPE" >&2
    echo "Start the matching pyvnet bridge first." >&2
    exit 1
fi

if command -v wireshark >/dev/null 2>&1; then
    WIRESHARK=$(command -v wireshark)
elif [ -x /Applications/Wireshark.app/Contents/MacOS/Wireshark ]; then
    WIRESHARK=/Applications/Wireshark.app/Contents/MacOS/Wireshark
else
    echo "Cannot find Wireshark CLI or /Applications/Wireshark.app" >&2
    exit 1
fi

exec "$WIRESHARK" -k -i "$PIPE"
