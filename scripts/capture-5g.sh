#!/bin/sh
set -eu

duration="${1:-30}"
output_dir="${2:-captures}"
compose_project="${COMPOSE_PROJECT_NAME:-5gcore}"

case "$duration" in
    *[!0-9]*|'')
        echo "Usage: $0 [duration-seconds] [output-directory]" >&2
        exit 64
        ;;
esac

mkdir -p "$output_dir"
timestamp="$(date +%Y%m%d-%H%M%S)"

capture() {
    container="$1"
    interface="$2"
    output="$3"

    podman exec "$container" \
        timeout "$duration" tcpdump -U -n -s 0 -i "$interface" -w - \
        >"$output" &
}

capture "${compose_project}-ueransim-ue-1" any \
    "$output_dir/${timestamp}-ue.pcap"
capture "${compose_project}-ueransim-gnb-1" any \
    "$output_dir/${timestamp}-gnb-n2-n3.pcap"
capture "${compose_project}-upf-1" any \
    "$output_dir/${timestamp}-upf.pcap"

echo "Capturing for ${duration}s. Generate traffic now, for example:"
echo "  podman exec ${compose_project}-ueransim-ue-1 ping -I uesimtun0 8.8.8.8"

wait || true

echo "Wireshark capture files:"
for output in \
    "$output_dir/${timestamp}-ue.pcap" \
    "$output_dir/${timestamp}-gnb-n2-n3.pcap" \
    "$output_dir/${timestamp}-upf.pcap"
do
    if [ ! -s "$output" ]; then
        echo "Capture failed or produced no packets: $output" >&2
        exit 1
    fi
    ls -lh "$output"
done
